from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, connections, transaction

pytestmark = pytest.mark.django_db(transaction=True)
HOST = "brasilapi.com.br"


@pytest.fixture
def controls():
    from library.enrichment_controls import EnrichmentControls

    now = [datetime(2026, 12, 3, 12, tzinfo=UTC)]
    return EnrichmentControls(clock=lambda: now[0]), now


def _run_while_first_insert_is_uncommitted(first, second):
    contender_pid = Queue()

    def contend():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                contender_pid.put(cursor.fetchone()[0])
            return second()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            first_pid = cursor.fetchone()[0]
            first_result = first()
            contender = pool.submit(contend)
            second_pid = contender_pid.get(timeout=5)
            # Commit only after PostgreSQL reports that the second transaction is waiting.
            deadline = monotonic() + 5
            while monotonic() < deadline:
                cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [first_pid, second_pid])
                if cursor.fetchone()[0]:
                    break
                assert not contender.done(), "Contender finished before the first commit"
                sleep(0.01)
            else:
                pytest.fail("PostgreSQL did not report contention on the first insert")
        return first_result, contender.result(timeout=5)


def test_concurrent_operations_share_user_lease_and_expire(controls):
    store, now = controls
    from library.enrichment_controls import ControlLimited

    barrier = Barrier(2)

    def reserve(library):
        try:
            barrier.wait()
            return store.reserve_operation(uuid4(), 1, library)
        except ControlLimited as exc:
            return exc.reason
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        assert set(pool.map(reserve, [1, 2])) == {True, "concurrency"}
    now[0] += timedelta(minutes=2)
    nonce = uuid4()
    assert store.reserve_operation(nonce, 1, 3)
    assert not store.reserve_operation(nonce, 1, 3)
    store.finish_operation(nonce)
    assert store.reserve_operation(uuid4(), 1, 4)


def test_concurrent_first_http_reservation_has_one_winner(controls):
    from library.models import EnrichmentControlState

    store, now = controls
    nonce = uuid4()

    def reserve():
        return store.reserve_http(nonce, 1, HOST, paced=False, daily_budget=1)

    assert _run_while_first_insert_is_uncommitted(reserve, reserve) == (True, False)
    scope = f"provider:{HOST}"
    assert EnrichmentControlState.objects.get(pk=scope).requests == 1
    lease = EnrichmentControlState.objects.get(scope=scope, lease_until__gt=now[0])
    assert lease.pk == f"http:{nonce.hex}:1"


def test_concurrent_first_receipt_preserves_winning_binding_and_field(controls):
    from library.enrichment_controls import lock_receipt, record_field
    from library.models import EnrichmentApplyReceipt

    _, now = controls
    nonce = uuid4()
    expiry = now[0] + timedelta(hours=1)

    def apply(book_id, digest):
        with transaction.atomic():
            receipt = lock_receipt(nonce, 1, 2, book_id, expiry, now=now[0])
            record_field(receipt, "year", digest, digest, "applied", now=now[0])

    def apply_conflicting_binding():
        with pytest.raises(ValueError, match="binding"):
            apply(4, "c" * 64)

    _run_while_first_insert_is_uncommitted(lambda: apply(3, "a" * 64), apply_conflicting_binding)

    receipt = EnrichmentApplyReceipt.objects.get()
    assert (receipt.nonce, receipt.user_id, receipt.library_id, receipt.book_id) == (nonce, 1, 2, 3)
    assert receipt.token_expires_at == expiry
    assert receipt.fields == {
        "year": {
            "candidate_hash": "a" * 64,
            "persisted_hash": "a" * 64,
            "state": "applied",
            "at": now[0].isoformat(),
        }
    }


def test_operation_buckets_cross_libraries_and_separate_apply(controls):
    from library.enrichment_controls import ControlLimited

    store, _ = controls
    for library in range(1, 31):
        nonce = uuid4()
        assert store.reserve_operation(nonce, 1, library)
        store.finish_operation(nonce)
    with pytest.raises(ControlLimited, match="budget") as exc:
        store.reserve_operation(uuid4(), 1, 31)
    assert exc.value.retry_after == 120
    assert store.reserve_operation(uuid4(), 1, 31, kind="apply")


def test_http_budget_pacing_idempotency_and_shared_circuit(controls):
    from library.enrichment_controls import ControlLimited

    store, now = controls
    nonce = uuid4()
    assert store.reserve_http(nonce, 1, HOST, paced=True, daily_budget=3)
    assert not store.reserve_http(nonce, 1, HOST, paced=True, daily_budget=3)
    store.record_response(nonce, 1, HOST, 200)
    with pytest.raises(ControlLimited, match="pacing"):
        store.reserve_http(nonce, 2, HOST, paced=True, daily_budget=3)
    assert store.reserve_http(nonce, 2, HOST, paced=False, daily_budget=3)
    store.record_response(nonce, 2, HOST, 429, retry_after=7)
    with pytest.raises(ControlLimited, match="circuit") as exc:
        store.reserve_http(nonce, 3, HOST, paced=False, daily_budget=3)
    assert exc.value.retry_after == 7
    now[0] += timedelta(seconds=7)
    assert store.reserve_http(nonce, 3, HOST, paced=False, daily_budget=3)
    store.record_failure(nonce, 3, HOST)
    with pytest.raises(ControlLimited, match="budget"):
        store.reserve_http(nonce, 4, HOST, paced=False, daily_budget=3)


def test_receipt_binds_nonce_and_rejects_invalid_data_in_database(controls):
    from library.enrichment_controls import lock_receipt, record_field

    _, now = controls
    receipt_model = apps.get_model("library", "EnrichmentApplyReceipt")
    nonce = uuid4()
    expiry = now[0] + timedelta(hours=1)
    with transaction.atomic():
        receipt = lock_receipt(nonce, 1, 2, 3, expiry, now=now[0])
        record_field(receipt, "year", "a" * 64, "b" * 64, "applied", now=now[0])
        assert lock_receipt(nonce, 1, 2, 3, expiry, now=now[0]).fields["year"] == {
            "candidate_hash": "a" * 64,
            "persisted_hash": "b" * 64,
            "state": "applied",
            "at": now[0].isoformat(),
        }
        with pytest.raises(ValueError):
            lock_receipt(nonce, 1, 2, 4, expiry, now=now[0])
    for invalid in (
        {"fields": {"url": "https://example.com"}},
        {"fields": {"year": {}}},
        {"fields": []},
        {"fields": {"year": []}},
        {"fields": {"year": {**receipt.fields["year"], "at": "URL"}}},
        {"fields": {"year": {**receipt.fields["year"], "candidate_hash": None}}},
        {"fields": {"year": {**receipt.fields["year"], "persisted_hash": "raw value"}}},
        {"fields": {"year": {**receipt.fields["year"], "value": 2026}}},
        {"fields": {"year": {**receipt.fields["year"], "state": "raw"}}},
        {"state": "unknown"},
        {"expires_at": expiry - timedelta(days=1)},
        {"expires_at": expiry + timedelta(days=60)},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            receipt_model.objects.filter(pk=nonce).update(**invalid)
    with pytest.raises(ValueError):
        with transaction.atomic():
            lock_receipt(nonce, 1, 2, 3, expiry, now=expiry)


def test_expiration_indexes_and_bounded_cleanup(controls):
    from library.enrichment_controls import lock_receipt

    store, now = controls
    for i in range(4):
        nonce = uuid4()
        assert store.reserve_operation(nonce, i + 1, i + 1)
        with transaction.atomic():
            lock_receipt(nonce, i + 1, i + 1, i + 1, now[0] + timedelta(hours=1), now=now[0])
    now[0] += timedelta(days=10)
    state = apps.get_model("library", "EnrichmentControlState")
    receipt = apps.get_model("library", "EnrichmentApplyReceipt")
    for model in (state, receipt):
        assert model._meta.get_field("expires_at").db_index
    before = state.objects.count()
    store.cleanup(limit=2)
    assert state.objects.count() == before - 2
    assert receipt.objects.count() == 2


def test_http_leases_expire_and_late_failure_is_observed_once(controls):
    from library.enrichment_controls import ControlLimited

    store, now = controls
    nonce = uuid4()
    store.reserve_http(nonce, 1, HOST, paced=False)
    with pytest.raises(ControlLimited, match="concurrency"):
        store.reserve_http(nonce, 2, HOST, paced=False)
    now[0] += timedelta(minutes=2)
    store.reserve_http(nonce, 2, HOST, paced=False)
    store.record_failure(nonce, 1, HOST)
    store.record_failure(nonce, 1, HOST)
    store.record_failure(nonce, 2, HOST)
    store.reserve_http(nonce, 3, HOST, paced=False)
    store.record_failure(nonce, 3, HOST)
    with pytest.raises(ControlLimited, match="circuit"):
        store.reserve_http(nonce, 4, HOST, paced=False)


def test_store_outage_fails_closed(controls):
    from django.db import connection

    from library.enrichment_controls import ControlUnavailable

    store, _ = controls
    # Transactional rename simulates a migration lag. Roll back after the probe.
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE library_enrichmentcontrolstate RENAME TO temporarily_absent"
            )
        with pytest.raises(ControlUnavailable):
            store.reserve_http(uuid4(), 1, HOST, paced=False)
        transaction.set_rollback(True)


def test_clock_rollback_cannot_reset_the_daily_provider_budget(controls):
    from library.enrichment_controls import ControlLimited

    store, now = controls
    nonce = uuid4()
    store.reserve_http(nonce, 1, HOST, paced=False, daily_budget=1)
    store.record_response(nonce, 1, HOST, 200)
    now[0] -= timedelta(days=1)
    with pytest.raises(ControlLimited, match="budget"):
        store.reserve_http(nonce, 2, HOST, paced=False, daily_budget=1)


def test_library_budget_is_shared_and_denial_is_atomic(controls):
    from library.enrichment_controls import ControlLimited, EnrichmentControls

    _, now = controls
    store = EnrichmentControls(clock=lambda: now[0], library_capacity=1)
    store.reserve_operation(uuid4(), 1, 2)
    nonce = uuid4()
    with pytest.raises(ControlLimited, match="budget"):
        store.reserve_operation(nonce, 2, 2)
    now[0] += timedelta(hours=1)
    assert store.reserve_operation(nonce, 2, 2)


def test_field_removal_is_irreversible_within_the_same_receipt(controls):
    from library.enrichment_controls import lock_receipt, record_field

    _, now = controls
    with transaction.atomic():
        receipt = lock_receipt(uuid4(), 1, 2, 3, now[0] + timedelta(hours=1), now=now[0])
        record_field(receipt, "year", "a" * 64, "b" * 64, "applied", now=now[0])
        record_field(receipt, "year", "a" * 64, "b" * 64, "removed_after_apply", now=now[0])
        with pytest.raises(ValueError, match="removed"):
            record_field(receipt, "year", "a" * 64, "b" * 64, "applied", now=now[0])


def test_real_constraints_and_indexes_on_control_rows(controls):
    from django.db import connection

    from library.models import EnrichmentApplyReceipt, EnrichmentControlState

    _, now = controls
    with connection.cursor() as cursor:
        for model in (EnrichmentApplyReceipt, EnrichmentControlState):
            catalog = connection.introspection.get_constraints(cursor, model._meta.db_table)
            assert any(c["index"] and c["columns"] == ["expires_at"] for c in catalog.values())
            assert any(
                c["primary_key"] and c["columns"] == [model._meta.pk.column]
                for c in catalog.values()
            )
        assert catalog["enrich_active_leases"]["columns"] == ["scope", "lease_until"]
    with pytest.raises(IntegrityError), transaction.atomic():
        EnrichmentControlState.objects.create(key="invalid", updated_at=now[0], tokens=-1)
