---
name: ui-regression-review
description: "Review a GitHub PR for UI changes, layout regressions, visual defects, and alignment with an explicitly linked Figma design. Use when asked whether a PR makes the UI look bad, breaks layout, matches Figma, or needs visual validation."
argument-hint: "<full GitHub pull request URL>"
---

# UI Regression Review

Review a GitHub pull request for UI changes and likely layout regressions. This
is an LLM review flow, not a deterministic linter. Be conservative: flag only
concrete risks with evidence, and require manual UI review when source or design
context cannot decide safely.

## Scope and Safety

Require one full GitHub pull request URL in the form
`https://github.com/<owner>/<repo>/pull/<number>`. If it is missing or invalid,
ask for the full URL and stop. Do not infer repository context from a bare PR
number.

This workflow is read-only and report-only:

- Do not edit local or repository files.
- Do not post comments, submit reviews, update checks, or change the PR.
- Do not create or modify Figma content.
- Do not use `web_fetch`, local `git`, or `gh` to retrieve GitHub content.

## Step 1 - Collect the PR Diff

1. Parse the owner, repository, and PR number from the URL.
2. Use Tool Search to find the authenticated GitHub pull-request and repository
   read tools. Select only tools whose names belong to `github-mcp-readonly`.
3. Read PR metadata and body, changed files, patches, base/head refs, and linked
   issue context when available.
4. If a patch is omitted or truncated, read the relevant file at the base and
   head refs through `github-mcp-readonly` and compare only the affected area.
5. Record new-file line numbers for findings whenever the available patch or
   file content makes them identifiable.

If authenticated PR access fails, return a concise access error. Never claim a
review passed without obtaining the changed files and enough patch or base/head
content to assess them.

## Step 2 - Decide Whether Product UI Changed

Classify a file or hunk as product UI when it changes user-visible UI code,
including:

- Swing components such as `JPanel`, `JBLabel`, `JButton`, `JBPopupFactory`,
  `ActionToolbar`, `ToolWindow`, `DialogWrapper`, `ListPopup`, borders, icons,
  or dimensions.
- Compose or Jewel code such as `@Composable`, `Modifier`, `Row`, `Column`,
  `Box`, `LazyColumn`, `JewelComposePanel`, `org.jetbrains.jewel.*`, or
  `androidx.compose.*`.
- UI feature areas such as `chat/`, `agent/input/`, `agentHarness/ui/`,
  `model/ui/`, `customization/dialog/`, `mcp/*dialog*`, inline chat UI, and
  tool-window factories or actions.

Do not treat these as product UI regressions by themselves:

- `test-plans/**`
- `ui-tests-new/probe-scripts/**`
- Documentation, workflows, and pure tests

Mention supporting UI artifacts separately from product UI changes.

## Step 3 - Assess Layout Risk

Use source-aware judgment rather than keyword matching.

### Low Risk

- Text-only copy, tooltip, or notification changes.
- Action wiring with no visual layout change.
- Test, probe, or plan-only changes.

### Medium Risk

- Visibility or enabled-state changes.
- Icons, borders, insets, padding, or spacing.
- New popup, menu, or tool-window actions.
- Small changes inside an existing flexible layout.

### High Risk

- A new visible component or screen.
- Dialog or popup sizing.
- Fixed dimensions such as `preferredSize`, `minimumSize`, `maximumSize`,
  `width`, or `height`.
- Compose sizing such as `fillMaxSize`, `weight`, fixed `width` or `height`,
  custom `Layout`, or `MeasurePolicy`.
- Scroll or resize behavior.
- Shared chat, input, model, or customization UI used by multiple providers.
- Remote-development or backend Compose creation risk.

## Step 4 - Check Concrete Regression Patterns

For each product UI hunk, check for:

- Fixed width or height where content can vary.
- Missing scrolling for growing content.
- Toolbar or button overflow in narrow tool windows.
- Popup or dialog placement without a sane preferred size or owner.
- Hardcoded colors instead of `Style`, Jewel theme, or Copilot palette.
- Missing accessible names or descriptions on new interactive controls.
- Swing construction or mutation off the EDT.
- Compose `remember` or `LaunchedEffect` keys that can become stale or rerun
  every frame.
- Custom Compose measurement that can cause a remeasurement loop.
- Direct UI logic that changes shared LOCAL, BACKGROUND, or CLOUD components
  without provider isolation.

When present in the PR repository, read only the guidance relevant to a
finding through `github-mcp-readonly`:

- `.github/instructions/swing.instructions.md`
- `.github/instructions/redux-architecture.instructions.md`
- `.github/skills/compose-review/SKILL.md`
- `.github/skills/copilot-palette/SKILL.md`
- `docs/patterns.md`

## Step 5 - Handle Figma References

Do not inspect or modify Figma content. If a Figma URL is present, use it only
as static context from the surrounding PR, issue, patch, or code comment. When
the available source evidence cannot decide whether the implementation matches
the design, request the smallest manual screenshot or AgentProbe check that
would settle it and report `Figma validation: skipped (not available)`.

## Step 6 - Output the Gate Report

Use this exact structure. Prefer useful summaries over raw counts.

```markdown
<!-- ui-regression-gate -->
<!-- gate-result: PASSED|NEEDS_MANUAL_REVIEW|BLOCKED -->
### 🖼️ UI Regression Gate

✅ **No UI regression risk found**
or
⚠️ **Manual UI validation required**
or
❌ **UI regression risk found**

<2-5 sentence summary: what UI changed, whether layout risk was found, and what static evidence supports the result. If no product UI changed, say that clearly.>

**Final check result:** PASSED|NEEDS_MANUAL_REVIEW|BLOCKED

**UI changes reviewed**
- `path:line` - <what changed visually and why it matters>

**Layout regression findings**
- `path:line` - <ok|risk|broken>. **Source:** static check. <evidence and impact>.

**Required action**
- <none|smallest code fix|manual AgentProbe/screenshot validation|update/add Figma URL because the linked design no longer matches>

**Figma validation:** not needed|skipped (no design URL provided)|skipped (not available)
```

Apply these result rules:

- `PASSED`: no product UI changed, or reviewed product UI has no concrete
   layout risk based on static evidence.
- `NEEDS_MANUAL_REVIEW`: product UI changed and available source/design
  evidence cannot decide safely. Name the smallest exact screenshot,
  AgentProbe, or test-plan check that would settle it.
- `BLOCKED`: static review finds a likely broken layout or an existing design
   link is stale or mismatched.

Use `none` for empty findings when no product UI changed. Cite paths and line
numbers when possible. Keep every finding concrete and do not report vague
speculative risks.