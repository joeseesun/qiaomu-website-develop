# Website Deploy Workflow

This reference captures the repeatable Qiaomu website publishing workflow for Vercel, GitHub, and Cloudflare. It is written for agents performing the work, not for end users reading a marketing guide.

## Trigger Phrases

Use this workflow when the user says things like:

- "发布到 Vercel"
- "绑定这个域名"
- "用 style.qiaomu.ai 部署"
- "关联我们的 GitHub"
- "以后 Vercel cli 部署都用这个方式"
- "Cloudflare 网站开发部署"
- "用 Wrangler 发布 Pages/Workers"

Do not route here for simple DNS education, casual domain-name brainstorming, or a code change that will not be deployed.

## Required Local Tools

Run these checks before making remote changes:

```bash
gh auth status
vercel whoami
wrangler whoami
```

For Cloudflare DNS writes, require one environment variable:

```bash
export CLOUDFLARE_API_TOKEN="..."
```

`CF_API_TOKEN` is also accepted by the helper script. The token must have Cloudflare zone read access and DNS edit/write access for the target zone. Do not store tokens in repo files or generated docs.

## Vercel + GitHub + Cloudflare Domain Workflow

1. Inspect the project:
   - confirm the root directory
   - read `package.json`
   - use existing build/test/lint scripts
   - check `git status --short`
2. Prepare GitHub:
   - create a GitHub repo with `gh repo create` if requested and missing
   - ensure `origin` points to the intended repo
   - commit only relevant changes
   - run `git pull --rebase` before `git push` when a remote branch exists
3. Link Vercel:
   - `vercel link --yes`
   - or `vercel link --yes --project <project-name>`
4. Connect Vercel to GitHub:
   - `vercel git connect --yes`
   - or `vercel git connect <github-url> --yes`
5. Deploy production:
   - `vercel deploy --prod --yes`
6. Bind custom domain:
   - add the domain to the Vercel project
   - if Vercel returns a TXT verification challenge, create that TXT record in Cloudflare
   - fetch Vercel domain config and create the recommended DNS target
   - for subdomains, use a non-proxied CNAME
   - for apex domains, use A records recommended by Vercel
7. Verify:
   - ask Vercel to verify the project domain
   - poll Vercel domain config until `misconfigured` is false
   - `curl -I -L https://<domain>`

Use the helper script for steps 3-7 when possible:

```bash
python3 /Users/joe/.agents/skills/qiaomu-website-develop/scripts/qiaomu_site_deploy.py \
  vercel-cloudflare \
  --project-dir /path/to/site \
  --domain style.qiaomu.ai \
  --connect-git \
  --deploy \
  --wait
```

## Cloudflare Pages Workflow

Use Cloudflare Pages when the site is static or the project already uses Pages-compatible output.

Typical flow:

```bash
npm run build
wrangler pages deploy dist --project-name <project-name> --branch main --commit-dirty=true
```

Replace `dist` with the actual output directory (`out`, `build`, `.output/public`, etc.). If a custom domain is needed, configure it through the Cloudflare Pages project and make sure DNS records do not conflict. If the domain is on the same Cloudflare account, prefer Cloudflare-managed custom domain setup over hand-writing records.

## Cloudflare Workers Workflow

Use Workers for SSR, APIs, edge apps, or static assets served through Workers.

Typical flow:

```bash
wrangler deploy --name <worker-name>
```

For static assets through Workers:

```bash
wrangler deploy --name <worker-name> --assets ./dist
```

For a direct custom domain or route, use explicit deployment flags supported by the local Wrangler version:

```bash
wrangler deploy --name <worker-name> --domain example.com
wrangler deploy --name <worker-name> --route "example.com/*"
```

Workers custom domains and routes depend on account and zone configuration, so verify with `wrangler deploy --help` before running.

## Qiaomu Successful Example

Recent working Vercel + Cloudflare binding:

- GitHub repo: `https://github.com/joeseesun/qiaomu-artist-style`
- Vercel project: `qiaomu-artist-style`
- Vercel URL: `https://qiaomu-artist-style.vercel.app`
- Custom domain: `https://style.qiaomu.ai`
- Cloudflare TXT: `_vercel.qiaomu.ai = vc-domain-verify=style.qiaomu.ai,0b3a0659f8ebbfffde50`
- Cloudflare CNAME: `style.qiaomu.ai = ab24fed6a05ebe18.vercel-dns-017.com`
- CNAME proxy: disabled
- Verification: `curl -I https://style.qiaomu.ai` returned `HTTP/2 200`

This example is evidence of the workflow shape, not a template for future DNS values. Always use the Vercel API response for the current domain.

## Provider References

- Vercel CLI deployment docs: https://vercel.com/docs/cli/deploying-from-cli
- Vercel CLI git docs: https://vercel.com/docs/cli/git
- Vercel project-domain API docs: https://vercel.com/docs/rest-api/reference/endpoints/projects/add-a-domain-to-a-project
- Cloudflare API token permissions: https://developers.cloudflare.com/fundamentals/api/reference/permissions/
- Wrangler Pages deploy command: https://developers.cloudflare.com/workers/wrangler/commands/#pages-deploy
- Wrangler Workers deploy command: https://developers.cloudflare.com/workers/wrangler/commands/#deploy

## Failure Modes

- `wrangler whoami` works but DNS writes fail: Wrangler OAuth does not imply the helper script can edit DNS. Export a Cloudflare API token with zone read and DNS edit/write access.
- Vercel returns domain verification challenges: create the TXT record first, then call verify.
- Cloudflare CNAME conflicts: delete conflicting A, AAAA, and CNAME records for that hostname before creating the CNAME.
- Cloudflare proxied CNAME causes Vercel misconfiguration: set `proxied: false` for Vercel CNAME records unless the project has been explicitly designed for proxying.
- Apex domain cannot use CNAME in normal Cloudflare DNS: use Vercel-recommended A records.
- Production deployment succeeds but the custom domain still points to an old deployment: verify the project domain in Vercel and run `curl -I -L` after DNS propagation.
