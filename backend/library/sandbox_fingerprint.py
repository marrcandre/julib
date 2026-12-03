"""Hash local PostgreSQL table contents without returning row values."""

import hashlib
import json

from django.db import connection


def fingerprint(connection=connection) -> dict[str, object]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        database = cursor.fetchone()[0]
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
        tables = [row[0] for row in cursor.fetchall()]
        result_tables = []
        for table in tables:
            cursor.execute(f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"')
            rows = [
                json.dumps(
                    row, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")
                )
                for row in cursor.fetchall()
            ]
            rows.sort()
            digest = hashlib.sha256("\n".join(rows).encode()).hexdigest()
            result_tables.append({"name": table, "row_count": len(rows), "sha256": digest})
        cursor.execute(
            """SELECT sequencename FROM pg_sequences WHERE schemaname = 'public'
               ORDER BY sequencename"""
        )
        sequence_names = [row[0] for row in cursor.fetchall()]
        sequences = []
        for name in sequence_names:
            quoted = name.replace('"', '""')
            cursor.execute(f'SELECT last_value, is_called FROM "{quoted}"')
            state = cursor.fetchone()
            sequences.append(
                {
                    "name": name,
                    "state_sha256": hashlib.sha256(
                        json.dumps(state, separators=(",", ":")).encode()
                    ).hexdigest(),
                }
            )
        cursor.execute(
            "SELECT conname, pg_get_constraintdef(oid), convalidated FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY conname"
        )
        constraints = [list(row) for row in cursor.fetchall()]
        cursor.execute(
            """SELECT 'relation', n.nspname, c.relname,
                      CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE grantee.rolname END,
                      acl.privilege_type, acl.is_grantable
               FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace
               CROSS JOIN LATERAL aclexplode(COALESCE(
                   c.relacl,
                   acldefault(CASE WHEN c.relkind = 'S' THEN 'S'::\"char\" ELSE 'r'::\"char\" END, c.relowner)
               )) AS acl
               LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee
               WHERE n.nspname = 'public' AND c.relkind IN ('r', 'S')
               UNION ALL
               SELECT 'schema', n.nspname, '',
                      CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE grantee.rolname END,
                      acl.privilege_type, acl.is_grantable
               FROM pg_namespace n
               CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl, acldefault('n'::\"char\", n.nspowner))) AS acl
               LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee
               WHERE n.nspname = 'public'
               ORDER BY 1, 2, 3, 4, 5, 6"""
        )
        grants = [list(row) for row in cursor.fetchall()]
    return {
        "database": database,
        "tables": result_tables,
        "sequences": sequences,
        "constraints_sha256": hashlib.sha256(
            json.dumps(constraints, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "grants_sha256": hashlib.sha256(
            json.dumps(grants, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
