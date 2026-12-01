"""Assistant d'accueil des nouveaux arrivants (POC) — hosted agent Python.

Le cœur (`assistant`, `tools`, `ticketing_client`) ne dépend d'aucun SDK Microsoft :
les adaptateurs M365 Agents SDK / Agent Framework / agentserver sont isolés dans
`agent.hosting` et `agent.af_orchestrator` et importés paresseusement.
"""

__version__ = "0.1.0"
