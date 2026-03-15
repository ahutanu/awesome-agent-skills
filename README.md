# Awesome Agent Skills

[![Validate Skills](https://github.com/ahutanu/awesome-agent-skills/actions/workflows/validate-skills.yml/badge.svg)](https://github.com/ahutanu/awesome-agent-skills/actions/workflows/validate-skills.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Skills](https://img.shields.io/badge/skills-2-green.svg)](#available-skills)

A collection of [Agent Skills](https://agentskills.io/) for AI coding agents. Each skill is a self-contained instruction set that extends what your agent can do.

Works with Claude Code, GitHub Copilot, Cursor, Codex, OpenCode, and [40+ other agents](https://github.com/vercel-labs/skills#supported-agents).

## Install

```bash
npx skills add ahutanu/awesome-agent-skills
```

### Install a specific skill

```bash
npx skills add ahutanu/awesome-agent-skills --skill website-branding-extractor
npx skills add ahutanu/awesome-agent-skills --skill skill-from-cli
```

### List available skills

```bash
npx skills add ahutanu/awesome-agent-skills --list
```

### Install to a specific agent

```bash
npx skills add ahutanu/awesome-agent-skills -a claude-code
npx skills add ahutanu/awesome-agent-skills -a cursor
npx skills add ahutanu/awesome-agent-skills -a github-copilot
```

## Available Skills

### website-branding-extractor

Extract branding assets from any website, mirror its design system locally, generate reusable static templates, and validate visual fidelity against the source.

**Use when:**
- Extracting brand assets (logos, fonts, colors, images) from a website
- Generating a self-contained static template that matches the source site
- Inventorying all assets on a given URL or domain
- Validating whether a locally built template matches the original UI

**What it does:**
1. Crawls sitemaps and pages to discover all assets
2. Downloads everything into a local directory with checksums
3. Builds a self-contained static template bundle with extracted brand tokens
4. Validates visual fidelity via screenshot comparison (desktop + mobile)

**Includes:** 5 Python scripts, reference docs, quality gates, and unit tests.

### skill-from-cli

Auto-generate Agent Skills from any CLI tool. Crawls the `--help` tree, researches real-world usage patterns, and produces a curated SKILL.md with references.

**Use when:**
- Creating an agent skill for a command-line tool
- Turning a CLI's help output into agent-consumable instructions
- Generating structured documentation from any CLI framework

**What it does:**
1. Detects the CLI framework (Cobra, Click, Argparse, Clap, and more)
2. Recursively crawls the full `--help` tree
3. Researches real-world workflows, gotchas, and best practices
4. Generates a production-ready SKILL.md organized by task, not by command tree

**Includes:** Reference doc covering detection patterns for all major CLI frameworks.

## Skill Structure

Each skill lives in `skills/<skill-name>/` and contains:

```
skills/<skill-name>/
├── SKILL.md              # Instructions for the agent (required)
├── scripts/              # Automation scripts (optional)
├── references/           # Supporting documentation (optional)
└── tests/                # Tests (optional)
```

Every `SKILL.md` has YAML frontmatter with a `name` and `description` that the `npx skills` CLI uses for discovery and installation.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on adding new skills or improving existing ones.

## License

[MIT](LICENSE)
