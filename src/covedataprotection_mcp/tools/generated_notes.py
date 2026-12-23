"""Per-tool wording and flags for the Cove tools (read by generated.py through _hook)."""
import re

from .generated_ops import OPS

_UNDO = {
    "Remove": "Permanently deletes it; the API has no undelete, so it cannot be recovered through this server.",
    "Reset": "Discards the current customisation and returns to the defaults; the previous values cannot be recovered through this server.",
}
_SPECIAL = {
    "covedataprotection_remove_account_data": "Permanently deletes the backup data of the device; it cannot be undone.",
    "covedataprotection_remove_personal_data": "Permanently erases personal data of the partner for the period given; it cannot be undone.",
    "covedataprotection_remove_storage": "Deletes the storage definition; backup data kept on it may become unreachable. Cannot be undone.",
    "covedataprotection_remove_storage_node": "Deletes the storage node definition; it cannot be undone.",
    "covedataprotection_relocate_account_node_by_token": "Moves a device's backup data to another storage node; the move is not reversible by this call alone.",
    "covedataprotection_return_account_to_home_location": "Moves the device back to its home storage location.",
    "covedataprotection_change_partner_state": "Changes the lifecycle state of a partner (for example suspend or delete); some transitions cannot be undone.",
    "covedataprotection_control_job": "Starts, stops or cancels a job; a cancelled job is not resumed.",
    "covedataprotection_add_root_job": "Creates and starts a job on the executor; it runs immediately.",
    "covedataprotection_perform_view_delivery": "Sends the view delivery now: emails are sent and cannot be recalled.",
    "covedataprotection_send_user_invitation": "Sends an invitation email to the user; it cannot be recalled.",
    "covedataprotection_accept_eula": "Records acceptance of the EULA for the current partner; this is a legal act and is not reversible here.",
    "covedataprotection_decline_eula": "Records that the EULA was declined for the current partner.",
    "covedataprotection_set_end_customer_price": "Overwrites the end customer price for the partner; the previous value is not kept.",
    "covedataprotection_set_partner_price_currency": "Overwrites the price currency of the partner.",
    "covedataprotection_modify_accounts_batch": "Changes the given fields on every device listed in one call; partial results are reported per device.",
    "covedataprotection_register_email": "Registers the address for notifications.",
    "covedataprotection_unregister_email": "Unregisters the address; it stops receiving notifications, and can be registered again.",
    "covedataprotection_remove_account_label": "Removes the labels from the devices; labels can be added again.",
    "covedataprotection_add_partner_ex": "Creates a partner (optionally with a default device) and returns its id; creating it twice makes two. The reset-password link the vendor also returns is withheld. A partner can be deleted later with change_partner_state or remove_partner where permitted.",
    "covedataprotection_set_partner_branding": "Replaces the partner's branding archive with the one sent; the previous branding is not kept and cannot be recovered through this server.",
    "covedataprotection_set_partner_web_branding": "Replaces the partner's web branding archive with the one sent; the previous branding is not kept and cannot be recovered through this server.",
    "covedataprotection_modify_user_on_login": "Overwrites the user fields sent, as done at login; the previous values are not kept, so note them first.",
    "covedataprotection_reserve_storage_on_account_node": "Reserves the given amount of storage on the account node; the reservation can be changed by calling it again with another size.",
    "covedataprotection_update_statistics": "Posts statistics for a device installation; the numbers sent are stored and the earlier values for that posting are not kept.",
    "covedataprotection_unsubscribe_email_from_rule": "Removes the address behind the token from the notification rule; it can be registered again by an administrator.",
    "covedataprotection_unsubscribe_view_delivery": "Unsubscribes the recipient behind the token from the view delivery; it can be turned on again by an administrator.",
    "covedataprotection_opt_in_view_delivery": "Confirms the recipient behind the token for the view delivery; it can be unsubscribed again.",
    "covedataprotection_regenerate_partner_uid": "Replaces the partner UID with a new one and returns it; the old UID stops working for installers and integrations that use it and cannot be restored.",
    "covedataprotection_get_user_passport": "Issues a new passport for the user (a session credential); every call creates a new one and is logged by the vendor.",
    "covedataprotection_remove_labels": "Removes the labels from the device; labels can be added again.",
}
_VERB = re.compile(r"^(Add|Modify|Set|Update|Enable|Register|Remove|Reset|Accept|Decline|Send|Change|Control|Perform|Relocate|Return)")


def _effect(op):
    n, oid = op["name"], op["oid"]
    if n in _SPECIAL:
        return _SPECIAL[n]
    v = _VERB.match(oid).group(1) if _VERB.match(oid) else ""
    what = re.sub(r"(?<!^)(?=[A-Z])", " ", oid[len(v):]).lower() or "the item"
    if v in _UNDO:
        return f"Deletes {what}. {_UNDO[v]}" if v == "Remove" else f"{_UNDO[v]}"
    if v in ("Add",):
        return f"Creates {what} and returns the new id when the vendor gives one; creating it twice makes two. Can be removed again with the matching Remove tool where one exists."
    if v in ("Modify", "Set", "Update", "Enable"):
        return f"Changes {what} to the values sent (fields given replace the stored ones); the previous values are not kept, so note them first."
    return "Changes data in Cove Data Protection."


EFFECTS = {op["name"]: _effect(op) for op in OPS if op["cls"] in ("write", "high_risk")}
EFFECTS["covedataprotection_verify_encryption_key"] = (
    "Takes an encryption key as input and returns only true or false; every call is logged by the vendor as an attempt.")
EFFECTS["covedataprotection_get_account_id"] = "Takes an account password as input; the id is the only thing returned."
ADDITIVE = frozenset(op["name"] for op in OPS if op["oid"].startswith(("Add", "Register", "Send", "Perform")))
OVERWRITES = frozenset(op["name"] for op in OPS if op["oid"].startswith(("Modify", "Set", "Update", "Enable")))
