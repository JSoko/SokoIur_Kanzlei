# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .db_repo import AdressRepository
from .siu_io import SiuManager


@dataclass
class OfflineReconcileResult:
    pushed_new: int = 0
    pushed_modified: int = 0
    pulled_total: int = 0
    conflicts: int = 0


class OfflineStore:
    """
    Abwaertskompatibler Stub ohne SQLite-Abhaengigkeit.
    Offline-Datenhaltung erfolgt ueber Offline-PostgreSQL & OfflinePgJournal.
    """

    def __init__(self, siu: SiuManager) -> None:
        self.siu = siu

    def checkout_from_repo(self, repo: AdressRepository) -> int:
        records = repo.lade_alle(order_by="Name")
        try:
            self.siu.set_offline_sync_ausstehend(False)
        except Exception:
            pass
        return len(records)

    def lade_offline_alle(self, order_by: str = "Name") -> list[dict[str, Any]]:
        return []

    def speichere_offline(self, record: dict[str, Any], is_new: bool = False) -> dict[str, Any]:
        return dict(record)

    def reconcile_with_repo(
        self,
        repo: AdressRepository,
        conflict_resolver: Callable[[dict[str, Any], dict[str, Any]], str] | None = None,
    ) -> OfflineReconcileResult:
        return OfflineReconcileResult(pulled_total=len(repo.lade_alle(order_by="ID")))


class PostgresSqliteCache:
    """
    Abwaertskompatibler No-Op-Stub ohne SQLite (SQLite vollstaendig entfernt).
    SokoIur arbeitet direkt gegen Netzwerk-PostgreSQL oder Offline-PostgreSQL.
    """

    @staticmethod
    def _norm_table_name(table_name: str) -> str:
        tbl = (table_name or "").strip().lower()
        if tbl.startswith("public."):
            tbl = tbl[len("public."):]
        return tbl

    def __init__(self, siu: SiuManager, db_path: Path | None = None) -> None:
        self.siu = siu
        self.db_path: Path | None = Path(db_path) if db_path is not None else None

    def rebuild_cache(self) -> Path | None:
        return self.db_path

    def get_table_meta(self, table_name: str) -> dict[str, Any]:
        tbl = self._norm_table_name(table_name)
        return {
            "table_name": tbl,
            "last_refresh": "",
            "row_count": 0,
            "cached_rows": 0,
            "pending_count": 0,
            "db_path": str(self.db_path) if self.db_path is not None else "",
        }

    def get_all_meta(self) -> dict[str, dict[str, Any]]:
        return {}

    def next_temp_negative_id(self, table_name: str, pk_field: str = "id") -> int:
        return -1

    def cache_snapshot(
        self,
        table_name: str,
        rows: list[dict[str, Any]],
        pk_field: str = "id",
        replace_missing: bool = False,
    ) -> int:
        return 0

    def load_cached_rows(self, table_name: str) -> list[dict[str, Any]]:
        return []

    def load_cached_row_by_pk(
        self,
        table_name: str,
        pk_value: str,
        case_insensitive: bool = True,
    ) -> dict[str, Any] | None:
        return None

    def stage_change(
        self,
        table_name: str,
        pk_value: Any,
        record: dict[str, Any],
        op: str = "UPSERT",
    ) -> None:
        return None

    def pending_count(self, table_name: str | None = None) -> int:
        return 0

    def sync_pending_to_postgres(
        self,
        table_name: str,
        apply_fn: Callable[[str, str, dict[str, Any]], None],
    ) -> int:
        return 0
