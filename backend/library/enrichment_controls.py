"""Short PostgreSQL reservations. No network, sleep or transaction across caller I/O."""

import math
import re
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from functools import wraps
from uuid import UUID

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from .models import RECEIPT_FIELDS, EnrichmentApplyReceipt, EnrichmentControlState

LEASE = timedelta(seconds=60)
RETENTION = timedelta(days=1)


class ControlUnavailable(Exception):
    """No confirmed reservation. Suppress external I/O and use local fallback."""


class ControlLimited(Exception):
    def __init__(self, reason, seconds):
        self.reason = reason
        self.retry_after = max(1, math.ceil(seconds))
        super().__init__(reason)


@contextmanager
def _reservation_deadline(remaining):
    """Bound contested provider reservations to the caller's remaining I/O time."""
    if remaining is None:
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT setting::integer FROM pg_settings WHERE name = 'statement_timeout'")
        original_ms = cursor.fetchone()[0]
        applied_ms = original_ms

        def timed(execute, sql, params, many, context):
            nonlocal applied_ms
            # Let Django unwind its savepoints even when the reservation has expired.
            if not sql.startswith(("SAVEPOINT ", "RELEASE SAVEPOINT ", "ROLLBACK TO SAVEPOINT ")):
                ms = int(remaining() * 1000)
                if ms <= 0:
                    raise ControlLimited("deadline", 1)
                ms = min(ms, original_ms) if original_ms else ms
                if ms != applied_ms:
                    execute(
                        "SELECT set_config('statement_timeout', %s, true)",
                        [str(ms)],
                        False,
                        context,
                    )
                    applied_ms = ms
            return execute(sql, params, many, context)

        with connection.execute_wrapper(timed):
            yield
        # The atomic block rolls back on errors. Restore the setting on success
        # as well when called inside a longer transaction owned by the caller.
        if original_ms != applied_ms:
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(original_ms)])
        if remaining() <= 0:
            raise ControlLimited("deadline", 1)


def _atomic_control(method):
    @wraps(method)
    def guarded(*args, **kwargs):
        try:
            remaining = kwargs.pop("remaining", None)
            with transaction.atomic(), _reservation_deadline(remaining):
                return method(*args, **kwargs)
        except DatabaseError as exc:
            raise ControlUnavailable("enrichment_controls_unavailable") from exc

    return guarded


def _locked(key, now, **defaults):
    return EnrichmentControlState.objects.select_for_update().get_or_create(
        key=key, defaults={"updated_at": now, **defaults}
    )


def _nonce(value):
    return UUID(str(value)).hex


def _host_scope(host):
    from .providers import IMAGE_HOSTS, PROVIDER_API_HOSTS, archive_image_host

    canonical = host.lower().rstrip(".")
    if (
        canonical not in IMAGE_HOSTS
        and canonical not in PROVIDER_API_HOSTS.values()
        and not archive_image_host(canonical)
    ):
        raise ValueError("Unknown provider host")
    return f"provider:{canonical}"


def _request_key(nonce, sequence):
    if not isinstance(sequence, int) or sequence < 0:
        raise ValueError("Invalid request sequence")
    return f"http:{_nonce(nonce)}:{sequence}"


def _check_concurrency(scope, now, limit):
    leases = EnrichmentControlState.objects.filter(scope=scope, lease_until__gt=now)
    expiry = list(leases.order_by("lease_until").values_list("lease_until", flat=True)[:limit])
    if len(expiry) >= limit:
        raise ControlLimited("concurrency", (expiry[0] - now).total_seconds())


class EnrichmentControls:
    """True authorizes one dispatch. False means that nonce/sequence was already used.

    ControlLimited carries a sanitized reason and Retry-After seconds. Only pacing
    is eligible for an in-deadline wait and a new reservation. ControlUnavailable
    never authorizes a provider call. All deadlines use an aware UTC wall clock.
    """

    def __init__(self, *, clock=timezone.now, library_capacity=30, host_concurrency=1):
        if library_capacity < 1 or host_concurrency < 1:
            raise ValueError("Capacities must be positive")
        self.clock = clock
        self.library_capacity = library_capacity
        self.host_concurrency = host_concurrency

    @_atomic_control
    def reserve_operation(self, nonce, user_id, library_id, *, kind="lookup"):
        if kind not in ("lookup", "apply") or min(user_id, library_id) < 1:
            raise ValueError("Invalid operation")
        now = self.clock()
        scope = f"user:{int(user_id)}"
        key = f"operation:{_nonce(nonce)}"
        marker, created = _locked(key, now, scope=scope, expires_at=now + RETENTION)
        if not created:
            return False
        # One mutex per user shared by lookup and apply, including across libraries.
        mutex, _ = _locked(scope, now)
        now = self.clock()
        _check_concurrency(scope, now, 1)
        mutex.expires_at = now + RETENTION
        mutex.save(update_fields=["expires_at"])
        for bucket, capacity in (
            (scope, 30),
            (f"library:{int(library_id)}", self.library_capacity),
            (f"user_library:{int(user_id)}:{int(library_id)}", 30),
        ):
            row, _ = _locked(f"{kind}:{bucket}", now, tokens=capacity)
            elapsed = max(0.0, (now - row.updated_at).total_seconds())
            rate = capacity / 3600
            balance = min(capacity, row.tokens + elapsed * rate)
            if balance < 1:
                raise ControlLimited("budget", (1 - balance) / rate)
            row.tokens = balance - 1
            row.updated_at = max(now, row.updated_at)
            row.expires_at = now + RETENTION
            row.save(update_fields=["tokens", "updated_at", "expires_at"])
        marker.lease_until = now + LEASE
        marker.save(update_fields=["lease_until"])
        self.cleanup()
        return True

    @_atomic_control
    def finish_operation(self, nonce):
        EnrichmentControlState.objects.filter(key=f"operation:{_nonce(nonce)}").update(
            lease_until=None
        )

    @_atomic_control
    def reserve_http(self, nonce, sequence, host, *, paced, daily_budget=None):
        """Reserve immediately before dispatch after cache miss, for one canonical host.

        Always count usage, including when no daily quota was supplied. Zero disables
        dispatch, and interactive pacing applies only when paced=True.
        """
        if daily_budget is not None and daily_budget < 0:
            raise ValueError("Invalid daily budget")
        now = self.clock().astimezone(UTC)
        scope = _host_scope(host)
        marker, created = _locked(
            _request_key(nonce, sequence), now, scope=scope, expires_at=now + RETENTION
        )
        if not created:
            return False
        row, _ = _locked(scope, now)
        now = self.clock().astimezone(UTC)
        if row.blocked_until and row.blocked_until > now:
            raise ControlLimited("circuit", (row.blocked_until - now).total_seconds())
        if row.day is None or row.day < now.date():
            row.day = now.date()
            row.requests = 0
        if daily_budget is not None and row.requests >= daily_budget:
            tomorrow = datetime.combine(row.day + timedelta(days=1), time.min, tzinfo=UTC)
            raise ControlLimited("budget", (tomorrow - now).total_seconds())
        if paced and row.next_request_at and row.next_request_at > now:
            raise ControlLimited("pacing", (row.next_request_at - now).total_seconds())
        _check_concurrency(scope, now, self.host_concurrency)
        row.requests += 1
        row.next_request_at = max(row.next_request_at or now, now + timedelta(seconds=1))
        row.updated_at = now
        row.save(update_fields=["day", "requests", "next_request_at", "updated_at"])
        marker.lease_until = now + LEASE
        marker.save(update_fields=["lease_until"])
        self.cleanup()
        return True

    @_atomic_control
    def record_response(self, nonce, sequence, host, status_code, *, retry_after=None):
        """Consume the matching lease once. Retry-After must already be parsed to seconds."""
        scope = _host_scope(host)
        marker = (
            EnrichmentControlState.objects.select_for_update()
            .filter(key=_request_key(nonce, sequence), scope=scope, lease_until__isnull=False)
            .first()
        )
        if marker is None:
            return
        now = self.clock()
        row, _ = _locked(scope, now)
        if status_code == 429:
            row.rate_limits += 1
            seconds = 30 if retry_after is None else max(1, retry_after)
            # Never shorten an existing block or overflow on an extreme parsed value.
            max_seconds = (datetime.max.replace(tzinfo=UTC) - now).days * 86400
            deadline = now + timedelta(seconds=min(seconds, max_seconds))
            row.blocked_until = max(deadline, row.blocked_until or now)
        elif status_code is None or (status_code >= 400 and status_code != 404):
            row.failures += 1
            if row.failures >= 3:
                row.blocked_until = max(now + LEASE, row.blocked_until or now)
        else:
            row.failures = 0
            row.rate_limits = 0
        row.updated_at = now
        row.save(update_fields=["rate_limits", "failures", "blocked_until", "updated_at"])
        marker.lease_until = None
        marker.save(update_fields=["lease_until"])

    def record_failure(self, nonce, sequence, host):
        self.record_response(nonce, sequence, host, None)

    @_atomic_control
    def cleanup(self, *, limit=16):
        """Remove at most limit expired records from each table, skipping busy rows."""
        if not 1 <= limit <= 100:
            raise ValueError("Invalid cleanup limit")
        now = self.clock()
        for model in (EnrichmentControlState, EnrichmentApplyReceipt):
            ids = list(
                model.objects.select_for_update(skip_locked=True)
                .filter(expires_at__lte=now)
                .order_by("expires_at")
                .values_list("pk", flat=True)[:limit]
            )
            if ids:
                model.objects.filter(pk__in=ids).delete()


def lock_receipt(nonce, user_id, library_id, book_id, token_expires_at, *, now=None):
    """Called inside the same atomic block as the locked, authorized book update."""
    if not connection.in_atomic_block:
        raise RuntimeError("Receipt needs an active transaction")
    now = now or timezone.now()
    if now >= token_expires_at:
        raise ValueError("Expired token")
    receipt, _ = EnrichmentApplyReceipt.objects.select_for_update().get_or_create(
        nonce=nonce,
        defaults=dict(
            user_id=user_id,
            library_id=library_id,
            book_id=book_id,
            token_expires_at=token_expires_at,
            expires_at=token_expires_at + RETENTION,
        ),
    )
    if (receipt.user_id, receipt.library_id, receipt.book_id, receipt.token_expires_at) != (
        user_id,
        library_id,
        book_id,
        token_expires_at,
    ):
        raise ValueError("Nonce binding mismatch")
    return receipt


def record_field(receipt, field, candidate_hash, persisted_hash, state, *, now=None):
    """Update a locked receipt. Once marked removed, a field cannot be restored."""
    if not connection.in_atomic_block:
        raise RuntimeError("Receipt needs an active transaction")
    if field not in RECEIPT_FIELDS or state not in ("applied", "removed_after_apply"):
        raise ValueError("Invalid field or state")
    if not all(re.fullmatch("[a-f0-9]{64}", digest) for digest in (candidate_hash, persisted_hash)):
        raise ValueError("Invalid field digest")
    previous = receipt.fields.get(field)
    if previous:
        if (previous["candidate_hash"], previous["persisted_hash"]) != (
            candidate_hash,
            persisted_hash,
        ):
            raise ValueError("Digest mismatch")
        if previous["state"] == state:
            return
        if previous["state"] == "removed_after_apply":
            raise ValueError("Field was removed")
    elif state != "applied":
        raise ValueError("Field was never applied")
    receipt.fields[field] = dict(
        candidate_hash=candidate_hash,
        persisted_hash=persisted_hash,
        state=state,
        at=(now or timezone.now()).isoformat(),
    )
    receipt.save(update_fields=["fields"])
