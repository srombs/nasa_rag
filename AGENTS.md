## Agent skills

### Issue tracker

Specs and tickets live in local Markdown under `.scratch/`. Before creating, reading, or updating tracker artifacts, read `docs/agents/issue-tracker.md`.

### Triage labels

Use the five default triage roles. When assigning or interpreting ticket status, read `docs/agents/triage-labels.md`.

### Domain docs

This is a single-context repo: root `GLOSSARY.md` and `docs/adr/`. Before exploring domain terminology or architectural decisions, read `docs/agents/domain.md`.

## Pull request descriptions

Start every PR body with `## Review in plain English`, before the technical summary. Keep the existing technical sections below it.

Use a practical ASD-STE100 style, aiming for roughly 80% adherence as a readability target, not a measured compliance score. Use familiar words, active voice, and consistent terms.

Keep descriptive sentences to 25 words or fewer and instructions to 20 words or fewer. Give each sentence one main point. Explain necessary technical terms.

Cover the purpose, main changes, effect on users, verification results, and material review risks.

Include **What to check:** two or three concrete review steps with expected results. Include useful links or commands when they help the reviewer.

Include **Known limits:** identify untested behavior, incomplete checks, and work that needs separate verification. State when no known gaps remain.

For higher-risk changes, include **How to undo** with the practical recovery steps. Omit this item when it adds no useful information.

Keep file lists, diagrams, and detailed test output in the technical sections. Update the plain-English overview when the PR scope changes.
