"""Tenant entitlement, reservation and settlement workbench."""
from . import borrowing, grants, reconciliation, reservations, activity, admission
from .store import Ledger

GROUPS = ("grant", "reserve", "settle", "activity", "admission")
SCHEMA = grants.SCHEMA + borrowing.SCHEMA + reservations.SCHEMA + reconciliation.SCHEMA + activity.SCHEMA + admission.SCHEMA
OPERATIONS = {
    "scope": ("grant", grants.scope), "epoch": ("grant", grants.epoch),
    "grant": ("grant", grants.grant), "activate": ("grant", grants.activate),
    "entitlement": ("grant", grants.inspect), "pledge": ("reserve", borrowing.pledge),
    "revoke": ("reserve", borrowing.revoke), "reserve": ("reserve", reservations.reserve),
    "balance": ("reserve", reservations.inspect),
    "activity_domain": ("activity", activity.domain), "activity_source": ("activity", activity.enroll),
    "activity_commit": ("activity", activity.commit), "activity_cut": ("activity", activity.cut),
    "activity_report": ("activity", activity.report), "activity_bind": ("admission", admission.bind),
    "activity_qualify": ("admission", admission.qualify), "reading": ("settle", reconciliation.reading),
    "expire": ("settle", reconciliation.expire), "finalize": ("settle", reconciliation.finalize),
}


def open_ledger(path):
    return Ledger(path, SCHEMA, OPERATIONS)
