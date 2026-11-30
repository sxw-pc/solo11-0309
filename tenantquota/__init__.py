"""Tenant entitlement, reservation and settlement workbench."""
from . import borrowing, grants, reconciliation, reservations
from .store import Ledger

GROUPS = ("grant", "reserve", "settle")
SCHEMA = grants.SCHEMA + borrowing.SCHEMA + reservations.SCHEMA + reconciliation.SCHEMA
OPERATIONS = {
    "scope": ("grant", grants.scope), "epoch": ("grant", grants.epoch),
    "grant": ("grant", grants.grant), "activate": ("grant", grants.activate),
    "entitlement": ("grant", grants.inspect), "pledge": ("reserve", borrowing.pledge),
    "revoke": ("reserve", borrowing.revoke), "reserve": ("reserve", reservations.reserve),
    "succeed": ("reserve", reservations.succeed),
    "balance": ("reserve", reservations.inspect), "reading": ("settle", reconciliation.reading),
    "expire": ("settle", reconciliation.expire), "finalize": ("settle", reconciliation.finalize),
}


def open_ledger(path):
    return Ledger(path, SCHEMA, OPERATIONS)
