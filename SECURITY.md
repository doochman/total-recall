# Security Policy

## Supported versions

Only the latest minor release receives security fixes.

| Version | Supported |
|---------|-----------|
| the latest release | ✓ |
| anything older | ✗ (please upgrade) |

## Reporting a vulnerability

**Do not open a public GitHub issue.** Report it privately through GitHub: [Report a vulnerability](https://github.com/doochman/total-recall/security/advisories/new). Include:

- A description of the issue
- Steps to reproduce (a minimal PoC is ideal)
- The version and platform where you found it
- Your name / handle if you'd like credit (optional)

We'll acknowledge within **2 business days**, and aim to ship a fix within:

- **7 days** for critical severity (remote code execution, credential exfiltration, data loss)
- **30 days** for high severity (auth bypass, denial of service against a Hive, local privilege issues)
- **90 days** for medium/low severity

## What's in scope

- The `total-recall` Python package (all extras)
- The Hive server (`total-recall hive`)
- The MCP server (`total-recall serve`)
- The CLI (`total-recall`)
- Any file we ship in the PyPI wheel or sdist

## What's out of scope

- Third-party dependencies — please report upstream (we track advisories via Dependabot)
- Attacks that require an already-compromised local machine or an attacker with filesystem access to `~/.total_recall.db`
- Self-hosted Hive servers exposed on a network without auth. The Hive binds to this computer only by default; the board has
  people and roles (docs/SHARING-THE-BOARD.md), but the Hive's own API trusts whoever can reach it unless `HIVE_SECRET` is set.
- Social engineering, phishing, physical attacks

## How we keep it safe

The threat model, the trust boundaries, what each credential may do and what is not defended are in
[docs/SECURITY-MODEL.md](docs/SECURITY-MODEL.md). Automated checks on this repository:

- **CodeQL** (`.github/workflows/codeql.yml`): static analysis of the Python and the board's JavaScript on every pull request, on
  `main` and weekly.
- **OpenSSF Scorecard** (`.github/workflows/scorecard.yml`): the repository's supply-chain practices, published weekly.
- **pip-audit** (in `.github/workflows/ci.yml`): known vulnerabilities in the installed dependencies; the build fails when a fix exists.
- **Dependabot** (`.github/dependabot.yml`): weekly updates for Python packages, GitHub Actions and the Docker base image.
- **Secret scanning with push protection**: a repository setting the owner turns on (Settings › Code security).
- **Trusted Publishing**: releases reach PyPI without a stored PyPI token, and the server image is built and pushed to GHCR by CI.

## Coordinated disclosure

We follow standard 90-day coordinated disclosure. If we can't ship a fix in that window, we'll publish an advisory with mitigations and continue working on a fix in the open.

Fixed vulnerabilities are announced in:

- `CHANGELOG.md` under a `Security` heading
- A GitHub Security Advisory with the CVE (when assigned)
- A note in the release announcement

## Hall of fame

Researchers who report valid issues will be credited here (with their permission).

*Currently empty. Be the first.*

---

Thanks for helping keep Total Recall safe.
