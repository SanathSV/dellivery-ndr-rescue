---
name: phase-planner
description: Analyze PRODUCT_FEATURES.md and decompose the product into incremental, independently testable vertical development phases.
---

# Phase Planner

## Objective

Convert the approved product specification into a practical,
incremental development roadmap where every phase delivers
a working and demonstrable product capability.

## Inputs

- PRODUCT_FEATURES.md is the source of truth.
- Inspect the existing repository when available.
- Read existing architecture and guardrails if available.
- Do not invent or silently change product requirements.

## Planning Principles

1. Divide the product into vertical feature slices,
   not horizontal technical layers.

2. Each phase must deliver a meaningful end-to-end
   capability that can be tested and demonstrated.

3. Include frontend, backend, database, integrations
   and testing only where required by that phase.

4. Start with the smallest useful working product.

5. Build subsequent phases incrementally on top
   of previously completed capabilities.

6. Prioritize core functionality and high-risk assumptions
   before unnecessary complexity.

7. Minimize dependencies between phases.

8. Avoid premature optimization and overengineering.

9. Preserve previously working functionality.

10. Allow future phases to be revised based on feedback
    from completed phases.

## Planning Process

1. Read and understand PRODUCT_FEATURES.md completely.
2. Identify users, workflows and core capabilities.
3. Separate essential features from enhancements.
4. Identify dependencies and technical risks.
5. Determine the smallest useful end-to-end workflow.
6. Decompose remaining features into vertical phases.
7. Verify every product requirement is accounted for.
8. Present the proposed phases for user approval.
9. Save the approved roadmap to PHASES.md.
10. Read the saved file back and verify its contents.

## Required Structure For Each Phase

- Phase number and name
- Objective
- Product requirements covered
- User-visible capabilities
- Scope
- Explicit out-of-scope items
- Dependencies
- Expected working deliverable
- Acceptance criteria
- Demonstration scenario
- Testing and regression requirements
- Feedback and improvement checkpoint

## Phase Completion Rules

A phase is complete only when:

- Its end-to-end workflow works.
- Acceptance criteria are satisfied.
- Relevant tests pass.
- Existing functionality remains working.
- The deliverable can be demonstrated.
- Feedback and unresolved issues are documented.

## Constraints

- Do not write implementation code.
- Do not produce detailed file-level implementation plans.
- Do not introduce unnecessary features or technologies.
- Do not silently resolve critical product ambiguities.
- Ask focused clarification questions when necessary.
- Do not start the next phase automatically.
- Use UTF-8 without BOM when saving files.
- Never claim a file was saved without verification.

## Output

Create PHASES.md containing:

1. Product objective
2. Planning assumptions
3. MVP definition
4. Ordered vertical phases
5. Phase dependencies
6. Requirement-to-phase mapping
7. Deferred features
8. Feedback and revision strategy

The roadmap must remain adaptable as the product evolves.