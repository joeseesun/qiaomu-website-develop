#!/usr/bin/env python3
"""Qiaomu website deployment helpers.

The main command automates the repeated Vercel project domain + Cloudflare DNS
binding flow. It intentionally reads provider tokens from existing CLI auth or
environment variables and never prints secrets.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


VERCEL_API = "https://api.vercel.com"
CLOUDFLARE_API = "https://api.cloudflare.com/client/v4"
VERCEL_AUTH_PATH = Path.home() / "Library/Application Support/com.vercel.cli/auth.json"
VERCEL_PROJECT_FILE = ".vercel/project.json"


class DeployError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def run(
    command: list[str],
    cwd: Path | None = None,
    check: bool = True,
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]:
    display = " ".join(command)
    log(f"$ {display}")
    if dry_run:
        return subprocess.CompletedProcess(command, 0, "", "")
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
    )
    if result.stdout.strip():
        log(result.stdout.strip())
    if result.stderr.strip():
        log(result.stderr.strip())
    if check and result.returncode != 0:
        raise DeployError(f"command failed ({result.returncode}): {display}")
    return result


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def require_command(name: str) -> None:
    if not command_exists(name):
        raise DeployError(f"missing command: {name}")


def get_vercel_token() -> str:
    token = os.environ.get("VERCEL_TOKEN")
    if token:
        return token
    if VERCEL_AUTH_PATH.exists():
        data = read_json(VERCEL_AUTH_PATH)
        token = data.get("token")
        if token:
            return token
    raise DeployError(
        "missing Vercel token. Run `vercel login` or set VERCEL_TOKEN."
    )


def get_cloudflare_token(required: bool = True) -> str | None:
    token = os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CF_API_TOKEN")
    if token:
        return token
    if required:
        raise DeployError(
            "missing Cloudflare token. Export CLOUDFLARE_API_TOKEN or CF_API_TOKEN "
            "with zone read and DNS edit/write access for the target zone."
        )
    return None


def http_json(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
    provider: str = "vercel",
    ok_statuses: tuple[int, ...] = (200, 201),
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8")
            parsed = json.loads(payload) if payload else {}
            status = response.getcode()
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(payload) if payload else {}
        except json.JSONDecodeError:
            parsed = {"raw": payload}
        if exc.code not in ok_statuses:
            message = parsed.get("error") or parsed.get("errors") or parsed
            raise DeployError(f"{provider} API {method} {url} failed: {exc.code} {message}")
        return exc.code, parsed

    if status not in ok_statuses:
        raise DeployError(f"{provider} API {method} {url} returned {status}: {parsed}")
    return status, parsed


def vercel_url(path: str, team_id: str | None = None) -> str:
    query = ""
    if team_id:
        query = "?" + urllib.parse.urlencode({"teamId": team_id})
    return f"{VERCEL_API}{path}{query}"


def cf_url(path: str, query: dict[str, str] | None = None) -> str:
    suffix = ""
    if query:
        suffix = "?" + urllib.parse.urlencode(query)
    return f"{CLOUDFLARE_API}{path}{suffix}"


def load_vercel_project(project_dir: Path, project_name: str | None) -> dict[str, Any]:
    project_path = project_dir / VERCEL_PROJECT_FILE
    if project_path.exists():
        data = read_json(project_path)
        if project_name:
            data["projectName"] = project_name
        return data
    if not project_name:
        raise DeployError(
            f"{project_path} does not exist. Run `vercel link --yes` first or pass --project."
        )
    return {"projectName": project_name}


def add_vercel_domain(
    token: str,
    project: dict[str, Any],
    domain: str,
    dry_run: bool,
) -> dict[str, Any]:
    project_id = project.get("projectId") or project.get("projectName")
    if not project_id:
        raise DeployError("missing Vercel project id/name")
    team_id = project.get("orgId")
    encoded_project = urllib.parse.quote(str(project_id), safe="")
    url = vercel_url(f"/v10/projects/{encoded_project}/domains", team_id)
    body = {"name": domain}
    log(f"Adding Vercel domain {domain} to project {project_id}")
    if dry_run:
        log(f"[dry-run] POST {url} {json.dumps(body)}")
        return {"name": domain, "verified": False, "verification": []}
    try:
        _, data = http_json("POST", url, token, body, provider="vercel")
        return data
    except DeployError as exc:
        text = str(exc).lower()
        if "already" in text or "exists" in text or "domain_already" in text:
            log("Vercel domain already exists on this project; continuing.")
            return {"name": domain, "verified": True, "verification": []}
        raise


def verify_vercel_domain(
    token: str,
    project: dict[str, Any],
    domain: str,
    dry_run: bool,
) -> dict[str, Any]:
    project_id = project.get("projectId") or project.get("projectName")
    team_id = project.get("orgId")
    encoded_project = urllib.parse.quote(str(project_id), safe="")
    encoded_domain = urllib.parse.quote(domain, safe="")
    url = vercel_url(
        f"/v9/projects/{encoded_project}/domains/{encoded_domain}/verify",
        team_id,
    )
    log(f"Triggering Vercel verification for {domain}")
    if dry_run:
        log(f"[dry-run] POST {url}")
        return {}
    _, data = http_json("POST", url, token, {}, provider="vercel", ok_statuses=(200, 201, 202))
    return data


def get_vercel_domain_config(
    token: str,
    domain: str,
    team_id: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    encoded_domain = urllib.parse.quote(domain, safe="")
    url = vercel_url(f"/v6/domains/{encoded_domain}/config", team_id)
    log(f"Fetching Vercel DNS recommendation for {domain}")
    if dry_run:
        log(f"[dry-run] GET {url}")
        return {
            "misconfigured": True,
            "recommendedCNAME": [{"rank": 1, "value": "cname.vercel-dns.com."}],
            "recommendedIPv4": [{"rank": 1, "value": ["76.76.21.21"]}],
        }
    _, data = http_json("GET", url, token, provider="vercel")
    return data


def normalize_dns_value(value: str) -> str:
    return value.rstrip(".")


def best_recommended_cname(config: dict[str, Any]) -> str:
    items = config.get("recommendedCNAME") or []
    if items:
        ranked = sorted(items, key=lambda item: item.get("rank", 999))
        value = ranked[0].get("value")
        if value:
            return normalize_dns_value(str(value))
    return "cname.vercel-dns.com"


def best_recommended_a_values(config: dict[str, Any]) -> list[str]:
    items = config.get("recommendedIPv4") or []
    if items:
        ranked = sorted(items, key=lambda item: item.get("rank", 999))
        values = ranked[0].get("value") or []
        if isinstance(values, str):
            return [values]
        if values:
            return [str(value) for value in values]
    return ["76.76.21.21"]


def candidate_zones(domain: str) -> list[str]:
    labels = domain.strip(".").split(".")
    candidates = []
    for index in range(0, len(labels) - 1):
        zone = ".".join(labels[index:])
        if "." in zone:
            candidates.append(zone)
    return candidates


def find_cloudflare_zone(
    token: str,
    domain: str,
    zone_name: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    names = [zone_name] if zone_name else candidate_zones(domain)
    names = [name for name in names if name]
    if not names:
        raise DeployError(f"cannot infer Cloudflare zone for {domain}")
    for name in names:
        log(f"Looking up Cloudflare zone {name}")
        if dry_run:
            return {"id": "dry-run-zone-id", "name": name}
        _, data = http_json(
            "GET",
            cf_url("/zones", {"name": name}),
            token,
            provider="cloudflare",
        )
        results = data.get("result") or []
        if results:
            return results[0]
    raise DeployError(f"no Cloudflare zone found for {domain}; tried {', '.join(names)}")


def list_dns_records(
    token: str,
    zone_id: str,
    name: str,
    record_type: str | None = None,
) -> list[dict[str, Any]]:
    query = {"name": name}
    if record_type:
        query["type"] = record_type
    _, data = http_json(
        "GET",
        cf_url(f"/zones/{zone_id}/dns_records", query),
        token,
        provider="cloudflare",
    )
    return data.get("result") or []


def create_dns_record(
    token: str,
    zone_id: str,
    record_type: str,
    name: str,
    content: str,
    proxied: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    body = {
        "type": record_type,
        "name": name,
        "content": content,
        "ttl": 1,
        "proxied": proxied,
    }
    if record_type == "TXT":
        body.pop("proxied", None)
    log(f"Creating Cloudflare {record_type} {name} -> {content}")
    if dry_run:
        log(f"[dry-run] POST /zones/{zone_id}/dns_records {json.dumps(body)}")
        return body
    _, data = http_json(
        "POST",
        cf_url(f"/zones/{zone_id}/dns_records"),
        token,
        body,
        provider="cloudflare",
    )
    return data.get("result") or body


def delete_dns_record(
    token: str,
    zone_id: str,
    record: dict[str, Any],
    dry_run: bool = False,
) -> None:
    record_id = record.get("id")
    record_type = record.get("type")
    name = record.get("name")
    content = record.get("content")
    log(f"Deleting Cloudflare {record_type} {name} -> {content}")
    if dry_run:
        log(f"[dry-run] DELETE /zones/{zone_id}/dns_records/{record_id}")
        return
    http_json(
        "DELETE",
        cf_url(f"/zones/{zone_id}/dns_records/{record_id}"),
        token,
        provider="cloudflare",
    )


def ensure_txt_record(
    token: str,
    zone_id: str,
    name: str,
    value: str,
    dry_run: bool,
) -> None:
    if dry_run:
        create_dns_record(token, zone_id, "TXT", name, value, dry_run=True)
        return
    existing = list_dns_records(token, zone_id, name, "TXT")
    for record in existing:
        if record.get("content") == value:
            log(f"Cloudflare TXT already exists: {name}")
            return
    create_dns_record(token, zone_id, "TXT", name, value, dry_run=dry_run)


def ensure_cname_record(
    token: str,
    zone_id: str,
    name: str,
    target: str,
    dry_run: bool,
) -> None:
    if dry_run:
        for record_type in ("A", "AAAA", "CNAME"):
            log(f"[dry-run] would remove conflicting {record_type} records for {name}")
        create_dns_record(token, zone_id, "CNAME", name, target, proxied=False, dry_run=True)
        return

    records = list_dns_records(token, zone_id, name)
    for record in records:
        if record.get("type") in {"A", "AAAA", "CNAME"}:
            delete_dns_record(token, zone_id, record)
    create_dns_record(token, zone_id, "CNAME", name, target, proxied=False)


def ensure_a_records(
    token: str,
    zone_id: str,
    name: str,
    values: list[str],
    dry_run: bool,
) -> None:
    if dry_run:
        for record_type in ("A", "AAAA", "CNAME"):
            log(f"[dry-run] would remove conflicting {record_type} records for {name}")
        for value in values:
            create_dns_record(token, zone_id, "A", name, value, proxied=False, dry_run=True)
        return

    records = list_dns_records(token, zone_id, name)
    for record in records:
        if record.get("type") in {"A", "AAAA", "CNAME"}:
            delete_dns_record(token, zone_id, record)
    for value in values:
        create_dns_record(token, zone_id, "A", name, value, proxied=False)


def domain_is_apex(domain: str, zone_name: str) -> bool:
    return domain.strip(".").lower() == zone_name.strip(".").lower()


def apply_vercel_verification_records(
    token: str,
    zone_id: str,
    verification: list[dict[str, Any]],
    dry_run: bool,
) -> None:
    for item in verification:
        record_type = str(item.get("type") or "").upper()
        name = item.get("domain")
        value = item.get("value")
        if record_type == "TXT" and name and value:
            ensure_txt_record(token, zone_id, name, value, dry_run)
        elif record_type:
            log(f"Manual verification needed: {record_type} {name} -> {value}")


def wait_for_vercel_config(
    token: str,
    domain: str,
    team_id: str | None,
    timeout_seconds: int,
    interval_seconds: int,
) -> dict[str, Any]:
    deadline = time.time() + timeout_seconds
    last_config: dict[str, Any] = {}
    while True:
        last_config = get_vercel_domain_config(token, domain, team_id, dry_run=False)
        misconfigured = last_config.get("misconfigured")
        log(f"Vercel misconfigured={misconfigured}")
        if misconfigured is False:
            return last_config
        if time.time() >= deadline:
            return last_config
        time.sleep(interval_seconds)


def curl_verify(domain: str, dry_run: bool) -> None:
    url = f"https://{domain}"
    if not command_exists("curl"):
        log("curl not found; skipping HTTPS verification")
        return
    run(["curl", "-I", "-L", "--max-time", "30", url], check=False, dry_run=dry_run)


def preflight(args: argparse.Namespace) -> None:
    for command in ("git", "gh", "vercel", "wrangler"):
        if command_exists(command):
            log(f"ok: {command} -> {shutil.which(command)}")
        else:
            log(f"missing: {command}")
    if get_cloudflare_token(required=False):
        log("ok: Cloudflare API token is present in the environment")
    else:
        log("missing: CLOUDFLARE_API_TOKEN or CF_API_TOKEN")
    if os.environ.get("VERCEL_TOKEN") or VERCEL_AUTH_PATH.exists():
        log("ok: Vercel token source is available")
    else:
        log("missing: VERCEL_TOKEN or Vercel CLI auth")


def vercel_cloudflare(args: argparse.Namespace) -> None:
    project_dir = Path(args.project_dir).expanduser().resolve()
    if not project_dir.exists():
        raise DeployError(f"project directory not found: {project_dir}")
    domain = args.domain.strip().lower().replace("https://", "").replace("http://", "").strip("/")
    if "." not in domain:
        raise DeployError(f"invalid domain: {args.domain}")

    require_command("vercel")
    if args.connect_git:
        require_command("git")
    if args.deploy:
        require_command("vercel")

    if args.ensure_link:
        command = ["vercel", "link", "--yes"]
        if args.project:
            command.extend(["--project", args.project])
        run(command, cwd=project_dir, dry_run=args.dry_run)

    if args.connect_git:
        command = ["vercel", "git", "connect"]
        if args.github_url:
            command.append(args.github_url)
        command.append("--yes")
        run(command, cwd=project_dir, check=False, dry_run=args.dry_run)

    if args.deploy:
        run(["vercel", "deploy", "--prod", "--yes"], cwd=project_dir, dry_run=args.dry_run)

    project = load_vercel_project(project_dir, args.project)
    vercel_token = get_vercel_token()
    cloudflare_token = get_cloudflare_token(required=not args.no_dns and not args.dry_run)
    domain_result = add_vercel_domain(vercel_token, project, domain, args.dry_run)
    team_id = project.get("orgId")
    config = get_vercel_domain_config(vercel_token, domain, team_id, args.dry_run)

    if not args.no_dns:
        if cloudflare_token is None and args.dry_run:
            cloudflare_token = "dry-run-token"
        assert cloudflare_token is not None
        zone = find_cloudflare_zone(cloudflare_token, domain, args.zone, args.dry_run)
        zone_id = zone["id"]
        zone_name = zone["name"]
        verification = domain_result.get("verification") or []
        apply_vercel_verification_records(cloudflare_token, zone_id, verification, args.dry_run)
        if domain_is_apex(domain, zone_name):
            ensure_a_records(
                cloudflare_token,
                zone_id,
                domain,
                best_recommended_a_values(config),
                args.dry_run,
            )
        else:
            cname_target = args.cname_target or best_recommended_cname(config)
            ensure_cname_record(cloudflare_token, zone_id, domain, cname_target, args.dry_run)

    verify_vercel_domain(vercel_token, project, domain, args.dry_run)

    final_config = config
    if args.wait and not args.dry_run:
        final_config = wait_for_vercel_config(
            vercel_token,
            domain,
            team_id,
            timeout_seconds=args.timeout,
            interval_seconds=args.interval,
        )

    if args.check_http:
        curl_verify(domain, args.dry_run)

    log("\nSummary")
    log(f"- domain: https://{domain}")
    log(f"- project: {project.get('projectName') or project.get('projectId')}")
    log(f"- misconfigured: {final_config.get('misconfigured')}")
    if final_config.get("recommendedCNAME"):
        log(f"- recommended CNAME: {best_recommended_cname(final_config)}")
    if final_config.get("recommendedIPv4"):
        log(f"- recommended A: {', '.join(best_recommended_a_values(final_config))}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Qiaomu website deployment and domain binding helpers"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight_parser = subparsers.add_parser("preflight", help="check local CLI/auth readiness")
    preflight_parser.set_defaults(func=preflight)

    vc = subparsers.add_parser(
        "vercel-cloudflare",
        help="deploy/link a Vercel project and bind a Cloudflare-hosted domain",
    )
    vc.add_argument("--project-dir", default=".", help="local project directory")
    vc.add_argument("--project", help="Vercel project name when .vercel/project.json is absent")
    vc.add_argument("--domain", required=True, help="custom domain to bind")
    vc.add_argument("--zone", help="Cloudflare zone name, if it cannot be inferred")
    vc.add_argument("--github-url", help="GitHub repository URL for vercel git connect")
    vc.add_argument("--cname-target", help="override Vercel CNAME target")
    vc.add_argument("--ensure-link", action="store_true", help="run vercel link --yes first")
    vc.add_argument("--connect-git", action="store_true", help="run vercel git connect --yes")
    vc.add_argument("--deploy", action="store_true", help="run vercel deploy --prod --yes")
    vc.add_argument("--no-dns", action="store_true", help="skip Cloudflare DNS writes")
    vc.add_argument("--wait", action="store_true", help="poll Vercel until DNS is configured")
    vc.add_argument("--timeout", type=int, default=600, help="verification wait timeout seconds")
    vc.add_argument("--interval", type=int, default=20, help="verification poll interval seconds")
    vc.add_argument("--check-http", action="store_true", help="curl the final HTTPS URL")
    vc.add_argument("--dry-run", action="store_true", help="print actions without remote writes")
    vc.set_defaults(func=vercel_cloudflare)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
        return 0
    except DeployError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
