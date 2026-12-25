# ADR 0003: The LLM plans, deterministic code builds and validates

Status: accepted (2026-10-11)

## Context
Networks must be electrically valid and reproducible. LLM output is probabilistic.

## Decision
Agents produce structured specs (`FeederDesignSpec`) and edit commands through typed tools. A
deterministic builder creates topology and geometry; the rule engine validates; the user approves drafts.

## Consequences
- Every network change is auditable and replayable without the LLM.
- Agent quality is measured by evals on structured outputs and validation pass rates.
