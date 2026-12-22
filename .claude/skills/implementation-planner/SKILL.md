---
name: implementation-planner
description: Create a detailed technical implementation plan for a selected vertical development phase using the approved product specification and phase roadmap.
---

# Implementation Planner

## Objective

Translate a selected vertical phase into a practical,
executable technical implementation plan.

## Required Context

Read and understand:

- PRODUCT_FEATURES.md
- PHASES.md
- AGENTS.md or CLAUDE.md
- GUARDRAILS.md, if available
- PROGRESS.md, if available
- Existing repository structure and implementation
- Previously completed phases and test results

## Planning Instructions

1. Identify the selected phase and its acceptance criteria.
2. Inspect existing code before proposing new components.
3. Identify reusable modules and existing functionality.
4. Determine the simplest architecture that satisfies requirements.
5. Identify required dependencies and configurations.
6. Define data models, interfaces and API contracts.
7. Identify files to create, modify or reuse.
8. Break implementation into small, ordered, testable tasks.
9. Identify edge cases, failure scenarios and security risks.
10. Define unit, integration and end-to-end tests.
11. Define how the completed phase will be demonstrated.
12. Present architectural trade-offs and unresolved decisions.
13. Map implementation tasks to product requirements.
14. Identify a rollback strategy where necessary.

## Engineering Principles

- Avoid overengineering.
- Prefer existing components over new abstractions.
- Do not implement features belonging to future phases.
- Do not introduce dependencies without justification.
- Preserve existing functionality.
- Do not silently change product requirements.
- Prefer maintainable and modular implementations.
- Challenge unnecessary complexity.
- Ask focused questions when important decisions remain unresolved.
- Follow established repository conventions.
- Never assume that proposed tools or dependencies are available.

## Output Structure

- Phase objective
- Current repository assessment
- Requirements covered
- Proposed architecture
- Technical decisions and justification
- Files to create or modify
- API and data contracts
- Ordered implementation tasks
- Error handling
- Security considerations
- Testing strategy
- Acceptance criteria
- Demonstration procedure
- Risks and unresolved decisions
- Definition of done

## Completion Rules

- Present the plan to the user before implementation.
- Incorporate user feedback.
- After approval, save it to plans/PHASE_XX.md.
- Do not write implementation code.
- Do not start future phases.
- Use UTF-8 without BOM.
- Read saved files back and verify their contents.
- Never claim a file was saved without verification.