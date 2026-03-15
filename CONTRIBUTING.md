# Contributing

Thank you for your interest in contributing to Awesome Agent Skills.

## Adding a New Skill

1. **Create a directory** under `skills/` with a lowercase, hyphenated name:
   ```
   skills/my-new-skill/
   └── SKILL.md
   ```

2. **Write a `SKILL.md`** with valid YAML frontmatter:
   ```markdown
   ---
   name: my-new-skill
   description: Brief explanation of what the skill does and when to use it.
   ---

   # My New Skill

   Instructions for the agent.
   ```

3. **Follow these standards:**
   - `name` must be lowercase with hyphens, match the directory name, and be 64 characters or fewer.
   - `description` must be specific, include trigger conditions (when the skill should activate), and be 1024 characters or fewer.
   - SKILL.md body should be under 500 lines. Move detailed content into `references/` files.
   - Organize instructions by task or workflow, not by command reference.
   - Include concrete examples for every workflow.
   - If scripts are included, add tests.

4. **Optional directories:**
   - `references/` — Supporting docs, each focused on a single task.
   - `scripts/` — Automation scripts the skill invokes.
   - `tests/` — Unit or integration tests for scripts.

## Improving an Existing Skill

- Fix bugs, improve clarity, or add missing examples.
- Keep changes focused. One improvement per pull request.
- Run existing tests before submitting, if the skill has them.

## Pull Request Process

1. Fork this repository.
2. Create a branch: `git checkout -b add-my-skill` or `git checkout -b fix-skill-name`.
3. Make your changes.
4. Verify your SKILL.md frontmatter is valid YAML with both `name` and `description`.
5. Open a pull request with a clear title and description of what changed and why.

## Quality Checklist

Before submitting, verify:

- [ ] `name` field is lowercase-hyphenated and matches directory name
- [ ] `description` field is specific and includes trigger conditions
- [ ] SKILL.md body is under 500 lines
- [ ] Instructions are organized by task/workflow
- [ ] Concrete examples exist for each workflow
- [ ] Reference files (if any) are focused on a single task each
- [ ] No extraneous files (no README.md inside skill directories, no CHANGELOG per skill)
- [ ] Scripts (if any) have accompanying tests

## Code of Conduct

This project follows the [Contributor Covenant Code of Conduct](CODE_OF_CONDUCT.md). By participating, you agree to uphold these standards.
