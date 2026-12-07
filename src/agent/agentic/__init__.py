"""Orchestration agentique des espaces RH et technicien (Microsoft Agent Framework, Harness Agent, Agent Skills).

Le modèle raisonne et enchaîne des outils filtrés par rôle ; toute écriture passe par une approbation (carte de
confirmation Teams / Copilot) exécutée ici par le code, jamais par le modèle. `ORCHESTRATION_MODE=legacy` revient
instantanément aux parcours déterministes historiques.
"""
from __future__ import annotations

import os

MODES = ('agentic', 'legacy')


def orchestration_mode() -> str:
    """`ORCHESTRATION_MODE` : `agentic` (défaut) ou `legacy` (repli instantané, parcours déterministes)."""
    mode = (os.getenv('ORCHESTRATION_MODE') or 'agentic').strip().lower()
    if mode not in MODES:
        raise ValueError('ORCHESTRATION_MODE attendu : agentic ou legacy.')
    return mode


def newcomer_space_enabled() -> bool:
    """Espace du nouvel arrivant : désactivé par défaut (il n'a pas de poste pendant l'onboarding)."""
    return os.getenv('NEWCOMER_SPACE', '').strip() == '1'


def newcomer_day_one_enabled() -> bool:
    """Espace arrivant agentique du jour J (poste remis) : actif par défaut en mode agentic, `NEWCOMER_DAY_ONE=0`
    pour le couper. Il ne remplace pas l'espace historique `NEWCOMER_SPACE=1`."""
    return os.getenv('NEWCOMER_DAY_ONE', '').strip() != '0' and not newcomer_space_enabled()
