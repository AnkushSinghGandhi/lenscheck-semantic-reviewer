# Security policy

## Supported versions

Only the latest 5.x release is supported with security fixes. Upgrade before reporting an issue against an older
version.

## Reporting a vulnerability

Please **do not** open a public issue for a security problem. Instead:

- Use GitHub's private reporting: [Report a vulnerability](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/security/advisories/new)
  (the "Security" tab of this repo → "Report a vulnerability"). This reaches the maintainer privately.
- If that isn't available to you, reach out via [warriorwhocodes.com](https://warriorwhocodes.com).

Include what you found, how to reproduce it, and the affected version. You'll get an acknowledgement within a few
days and a fix or a response once it's triaged.

## Scope

Lenscheck is a static analyzer and dashboard that you run yourself (locally or in your own CI) against your own
repositories. There is no hosted Lenscheck service and no Lenscheck-operated server that holds your code — see
[LOCAL_VS_HOSTED.md](LOCAL_VS_HOSTED.md). Reports about the engine, the CLI, the GitHub Action or the dashboard
server (`lenscheck serve` / `lenscheck dashboard serve`) are in scope. There is no bug bounty.
