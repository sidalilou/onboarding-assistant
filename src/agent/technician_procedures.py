"""Procédures support fictives, réservées à l'espace technicien.

Volontairement hors du dossier `knowledge/` : le collaborateur ne doit jamais les recevoir.
Chaque contrôle est une attestation dans le ticketing fictif, jamais une action réelle.
"""
from __future__ import annotations

from dataclasses import dataclass

SOURCE = 'Procédure support POC (fictive)'


@dataclass(frozen=True)
class Procedure:
    objective: str
    steps: tuple[str, ...]
    checks: tuple[tuple[str, str], ...]
    evidence: str
    caution: str

    def check_ids(self) -> list[str]:
        return [check_id for check_id, _ in self.checks]

    def label(self, check_id: str) -> str:
        return dict(self.checks)[check_id]


PROCEDURES: dict[str, Procedure] = {
    # Créé par l'automatisation de l'annuaire à J-7 (simulée dans la démo) : référence pour un contrôle manuel.
    'account': Procedure(
        objective='Compte nominatif prêt au moins 5 jours avant l’arrivée.',
        steps=('Comparer l’identité, le service et la date d’arrivée avec la fiche d’arrivée.',
               'Créer le compte dans l’outil d’annuaire habituel, hors de l’assistant.',
               'Rattacher uniquement les groupes standard du service.',
               'Planifier l’enrôlement MFA en présentiel le jour de la remise du PC.'),
        checks=(('chk_account_1', 'Identité et date d’arrivée vérifiées sur la fiche'),
                ('chk_account_2', 'Groupes standard uniquement, aucun droit à privilège'),
                ('chk_account_3', 'Licence messagerie et Teams attribuée'),
                ('chk_account_4', 'Aucun secret transmis par chat ou par courriel')),
        evidence='Identifiant du compte noté au dossier, jamais le mot de passe.',
        caution='Ne jamais envoyer l’identifiant et le mot de passe temporaire par le même canal.'),
    'hardware': Procedure(
        objective='PC conforme et prêt, avec ses accessoires, avant l’installation des logiciels.',
        steps=('Réserver un PC du stock standard adapté au profil.',
               'Contrôler l’état physique, puis relever le numéro de série et l’étiquette.',
               'Enrôler le poste dans la gestion de parc, hors de l’assistant, puis attendre la conformité.',
               'Préparer le chargeur, la sacoche, le casque et la station d’accueil si elle est prévue.'),
        checks=(('chk_hardware_1', 'Numéro de série relevé et associé au dossier'),
                ('chk_hardware_2', 'Poste conforme : disque chiffré et mises à jour appliquées'),
                ('chk_hardware_3', 'Accessoires vérifiés et étiquetés'),
                ('chk_hardware_4', 'PC rangé en zone sécurisée jusqu’à la remise')),
        evidence='Numéro d’inventaire et état de conformité du poste.',
        caution='Un poste non conforme ne passe pas à l’étape suivante.'),
    'software': Procedure(
        objective='Socle standard et logiciels métier validés, testés avant la remise.',
        steps=('Comparer la liste du profil métier avec le catalogue autorisé.',
               'Déployer le socle : bureautique, navigateur, Teams et VPN.',
               'Déployer les logiciels métier validés par le responsable.',
               'Ouvrir une session de test et lancer chaque logiciel une fois.'),
        checks=(('chk_software_1', 'Liste validée par le responsable, catalogue uniquement'),
                ('chk_software_2', 'Socle standard installé et à jour'),
                ('chk_software_3', 'Logiciels métier lancés sans erreur'),
                ('chk_software_4', 'Licences logicielles affectées et tracées')),
        evidence='Liste des logiciels installés avec leur version.',
        caution='Toute demande hors catalogue passe par un ticket distinct.'),
    'charter': Procedure(
        objective='Charte informatique en vigueur lue et signée par le nouvel arrivant le jour de la remise, '
                  'sur le poste remis (il n’a pas de poste avant).',
        steps=('Présenter la version publiée de la charte sur le poste remis.',
               'Rappeler les points clés : mots de passe, données, usage personnel, incidents.',
               'Recueillir la signature électronique ou papier du nouvel arrivant.',
               'Archiver la preuve dans le dossier.'),
        checks=(('chk_charter_1', 'Version en vigueur présentée'),
                ('chk_charter_2', 'Signature du nouvel arrivant recueillie et datée'),
                ('chk_charter_3', 'Preuve archivée dans le dossier'),
                ('chk_charter_4', 'Questions éventuelles traitées')),
        evidence='Charte signée et datée, archivée au dossier.',
        caution='La signature est celle du nouvel arrivant : vous l’attestez, vous ne signez pas à sa place.'),
    'pc_handover': Procedure(
        objective='Remise accompagnée : le nouvel arrivant repart autonome sur son poste.',
        steps=('Se présenter au rendez-vous proposé par les RH et accepté par le nouvel arrivant.',
               'Vérifier l’identité en présentiel.',
               'Accompagner la première connexion et l’enrôlement MFA.',
               'Tester Teams, la messagerie et le VPN, puis faire signer le bon de remise.'),
        checks=(('chk_pc_handover_1', 'Identité vérifiée en présentiel'),
                ('chk_pc_handover_2', 'Première connexion et MFA réussies devant le technicien'),
                ('chk_pc_handover_3', 'Teams, messagerie et VPN testés'),
                ('chk_pc_handover_4', 'Bon de remise signé')),
        evidence='Bon de remise signé avec le numéro d’inventaire.',
        caution='Un créneau proposé n’est jamais présenté comme une réservation confirmée.'),
}
