# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in this project, please report it responsibly.

**Do not open a public issue.** Instead, email the maintainer directly or use GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability) feature on this repository.

## What Counts as a Security Issue

Agent skills execute instructions within AI coding agents that have access to your filesystem, shell, and potentially network. Security concerns include:

- A skill that exfiltrates data (sends files or environment variables to external services)
- A script that executes arbitrary code beyond its documented purpose
- A skill that modifies files outside its stated scope without user confirmation
- Instruction injection via SKILL.md content that causes the agent to bypass safety controls

## Response

Reports will be acknowledged within 48 hours. Confirmed vulnerabilities will be patched and disclosed responsibly.

## Scope

This policy covers the skills and scripts in this repository. It does not cover the `npx skills` CLI itself or third-party agents. For those, report to their respective maintainers.
