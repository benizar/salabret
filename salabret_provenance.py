"""Self-declared authorship attached to a specific local export."""

from datetime import datetime, timezone


def export_attribution(actor: object) -> dict[str, str]:
    """Record the supplied person's name and server time, never an inferred identity."""
    if not isinstance(actor, str) or not 1 <= len(actor.strip()) <= 120 or not actor.strip().isprintable():
        raise ValueError('Indica el nom de qui exporta (fins a 120 caràcters).')
    return {'exported_by': actor.strip(), 'exported_at': datetime.now(timezone.utc).isoformat()}
