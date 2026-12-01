"""Déclaration d'arrivée en langage naturel : extraction déterministe et validation."""
from datetime import date

from agent.arrival_parser import clean_arrival, match_person, parse_arrival

TODAY = date(2026, 11, 27)


def test_parses_names_dates_and_optional_fields():
    full = parse_arrival("Déclare l'arrivée de Jordan Martin le 5 janvier, service Comptabilité, "
                         "site Saint-Denis, manager Alex Morel", TODAY)
    assert full == {'name': 'Jordan Martin', 'arrivalDate': '2027-01-05', 'department': 'Comptabilité',
                    'location': 'Saint-Denis', 'manager': 'Alex Morel'}
    short = parse_arrival("nouvelle arrivée de Inès Ferreira le 12/01 au service des Achats à Montreuil", TODAY)
    assert (short['name'], short['arrivalDate'], short['department'], short['location']) == (
        'Inès Ferreira', '2027-01-12', 'Achats', 'Montreuil')
    assert parse_arrival("arrivée d'Élodie Petit demain", TODAY)['name'] == 'Élodie Petit'


def test_validation_rejects_unusable_values_and_reports_missing_fields():
    fields, missing = clean_arrival({'name': 'x', 'arrivalDate': '2030-01-01', 'department': 'a\nb'}, TODAY)
    assert fields == {} and missing == ['le nom', 'la date d’arrivée']
    assert match_person('support', [{'id': '1', 'name': 'Support POC'}, {'id': '2', 'name': 'Autre'}])['id'] == '1'
    assert match_person('POC', [{'id': '1', 'name': 'Support POC'}, {'id': '2', 'name': 'Autre POC'}]) is None
