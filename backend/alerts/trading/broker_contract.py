"""MT4 and virtual dealers share one fenced, registered command wire format."""

from .domain import digest, fail


def fence(acct, generation):
    if generation != acct.generation:
        fail("STALE_EXECUTOR", "Executor generation has been superseded")


def minute_early(identity, expected, actual):
    return (
        identity.get("environment") == "demo"
        and "dukascopy" in identity.get("broker", "").lower()
        and expected % 60000 == 0
        and actual == expected - 60000
    )


def command_frame(acct, cmd, generation, limit, guard):
    fence(acct, generation)
    if cmd.account_id != acct.id or cmd.state != "dispatched" or cmd.generation != generation:
        fail("STALE_EXECUTOR", "Command is not dispatched to this executor")
    return {
        "type": "command",
        **({"opening_guard": guard} if guard else {}),
        "command_id": cmd.id,
        "request_id": cmd.request_id,
        "intent_hash": digest(cmd.payload),
        "generation": generation,
        "identity": acct.identity,
        "expires_at": cmd.expires_at,
        "max_account_risk_usd": limit,
        "payload": cmd.payload,
    }
