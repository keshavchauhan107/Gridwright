"""Gridwright Study Service: OpenDSS studies and what-if scenarios for network.schema.json feeders.

Layout (see .claude/CLAUDE.md and docs/architecture.md):

    gridwright_study.core       feeder model, OpenDSS export and engine, scenarios, violations, overlays, daily runs
    gridwright_study.studies    one folder per study type (named as the study id) and the runner that dispatches to them
    gridwright_study.api        FastAPI app            gridwright_study.mcp_server  MCP tools
    gridwright_study.cli        Typer CLI              gridwright_study.jobs        worker processes
    gridwright_study.results    result store           gridwright_study.digest      model view
    gridwright_study.model      request models         gridwright_study.config      settings
    gridwright_study.errors
"""

__version__ = "0.1.0"
