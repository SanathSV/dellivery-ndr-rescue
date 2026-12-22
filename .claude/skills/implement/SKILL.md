---
name: implement
description: Execute an approved phase implementation plan incrementally while following repository guardrails, testing requirements and acceptance criteria.
---

# Implementation Mode

## Objective

Implement the selected phase according to its approved
technical plan and product requirements.

## Before Implementation

- Read PRODUCT_FEATURES.md.
- Read PHASES.md.
- Read the selected phase implementation plan.
- Read AGENTS.md and CLAUDE.md where applicable.
- Read GUARDRAILS.md, if available.
- Read PROGRESS.md, if available.
- Inspect the current repository and Git status.
- Identify existing changes and avoid overwriting unrelated work.
- Verify dependencies and environment configuration.
- Confirm that the selected implementation plan is approved.
- Identify the acceptance criteria before writing code.

## Execution Rules

1. Implement only the selected phase.
2. Follow the approved implementation plan.
3. Execute tasks in dependency order.
4. Make small, independently verifiable changes.
5. Reuse existing functionality wherever possible.
6. Write relevant tests alongside implementation.
7. Validate each meaningful implementation step.
8. Handle errors and edge cases explicitly.
9. Never hardcode secrets or credentials.
10. Do not introduce unnecessary dependencies.
11. Do not silently modify architectural decisions.
12. Do not proceed to future phases.
13. Follow established repository conventions.
14. Keep the product runnable throughout implementation.
15. Preserve previously completed functionality.
16. Avoid placeholder implementations for required features.
17. Do not use mock results as proof of real integration success.
18. Do not modify unrelated files.
19. Do not commit, push or deploy without authorization.

## Handling Problems

- Diagnose root causes before attempting fixes.
- Do not repeatedly apply speculative fixes.
- Inspect logs, errors and relevant source code.
- If the approved plan is unsuitable, explain why.
- Propose a revision before making material changes.
- Request approval for scope or architecture changes.
- Report blockers instead of pretending implementation succeeded.
- Record external dependencies that prevent verification.

## Testing and Validation

- Run relevant unit tests.
- Run integration tests where applicable.
- Run end-to-end tests where applicable.
- Run regression checks for previously working functionality.
- Verify the acceptance criteria individually.
- Test relevant edge cases and error scenarios.
- Distinguish automated tests from manual verification.
- Report tests that could not be executed.
- Never fabricate test results.

## Completion Criteria

A phase is ready for user validation only when:

- Selected phase requirements are implemented.
- Relevant tests pass.
- Existing functionality remains working.
- Acceptance criteria are verified.
- The end-to-end workflow can be demonstrated.
- Known limitations are documented.
- No unrelated features have been introduced.

## Final Report

Provide:

1. Features implemented
2. Files created or modified
3. Technical decisions made
4. Tests executed and actual results
5. Acceptance criteria status
6. Known limitations
7. Instructions to run the application
8. Manual demonstration procedure
9. Remaining issues
10. Recommendations for improvement

Update PROGRESS.md with:

- Current phase
- Completed tasks
- Pending tasks
- Test results
- Known blockers
- Decisions made
- Handover notes for another agent
- Manual validation status

## Feedback and Handover

- Stop after implementing the selected phase.
- Request manual validation and feedback.
- Incorporate approved feedback before the next phase.
- Update affected documentation when requirements change.
- Do not mark a phase complete before required validation.
- Do not automatically begin the next phase.

## File Handling

- Use UTF-8 without BOM.
- Verify saved file contents.
- Never claim success without verification.