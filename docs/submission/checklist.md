# Submission checklist (internal deadline Dec 30, 20:00 Santiago; official Dec 31, 10:15 EST)

Requirements from https://zyrelyx-global-ai-hackathon.devpost.com (read Dec 15, 2026).

| Requirement | Where | Status |
|---|---|---|
| Working build, live deployment | https://orkiestro.onrender.com | Done; live run verified Dec 15 |
| Source code access | https://github.com/ozcarrr/Orkiestro | Done; public (GitHub API 200 on Dec 15) |
| Technical walkthrough video | Script: `docs/submission/video-script.md` | Oscar: record, upload (YouTube unlisted or Vimeo), paste link |
| Architecture and setup summary | `README.md`, `docs/architecture.md`, `docs/api.md` | Done |
| Devpost text | `docs/submission/devpost.md` | Done; held-out numbers filled from `make judge` |
| Third-party credits | `CREDITS.md`, Devpost "Built with" | Done |
| Team members listed on Devpost | Devpost | Oscar |
| Eligibility (student, age of majority) | Devpost profile | Oscar |

Before submitting:
- Open the live site once; `/healthz` must say `"demo_data":"ready"`.
- The Render free Postgres expires Jan 14 (created Dec 15); judging ends Jan 8.
- Keep the uptime pinger on `/healthz` every 10 minutes through Jan 8.
- OpenRouter: about $3.70 left by the recorded costs (check the OpenRouter dashboard); the demo is capped at $0.10/day.
- Screenshots for the Devpost gallery: `docs/screenshots/03-awaiting-approval.png`, `04-plan.png`,
  `05-report-verified.png` (real run on the live site, Dec 15).
