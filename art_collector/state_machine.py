from __future__ import annotations

class InvalidStateTransitionError(ValueError):
    pass

TRANSITIONS = {
    "candidate": {"downloaded", "rejected", "failed"},
    "downloaded": {"scored", "rejected", "failed"},
    "scored": {"variant_resolved", "rejected", "variant_collapsed", "failed"},
    "variant_resolved": {"pending", "imported", "variant_collapsed", "failed"},
    "pending": {"imported", "failed"}, "imported": {"verified", "failed"},
    "verified": set(), "rejected": set(), "variant_collapsed": set(), "failed": set(),
}

def transition(old, new):
    if new not in TRANSITIONS.get(old, set()):
        raise InvalidStateTransitionError("%s -> %s" % (old, new))
    return new
