from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .db import Database


def region_hash(parts: list[tuple[int, int, int, int]]) -> str:
    canonical = json.dumps(sorted(parts), separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RecognitionCache:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(
        self,
        *,
        image_hash: str,
        preprocessing_version: str,
        model_id: str,
        model_config_hash: str,
        prompt_version: str,
        schema_version: str,
        region_hash_value: str = "",
    ) -> dict[str, Any] | None:
        connection = self.database.connect()
        try:
            row = connection.execute(
                """
                SELECT * FROM vision_cache
                 WHERE image_hash = ? AND preprocessing_version = ?
                   AND model_id = ? AND model_config_hash = ?
                   AND prompt_version = ? AND schema_version = ?
                   AND COALESCE(region_hash, '') = ?
                """,
                (
                    image_hash,
                    preprocessing_version,
                    model_id,
                    model_config_hash,
                    prompt_version,
                    schema_version,
                    region_hash_value,
                ),
            ).fetchone()
            if not row:
                return None
            connection.execute(
                "UPDATE vision_cache SET use_count = use_count + 1, "
                "last_used_at = CURRENT_TIMESTAMP WHERE cache_id = ?",
                (row["cache_id"],),
            )
            connection.commit()
            return json.loads(row["parsed_json"]) if row["parsed_json"] else None
        finally:
            connection.close()

    def put(
        self,
        *,
        image_hash: str,
        preprocessing_version: str,
        model_id: str,
        model_config_hash: str,
        prompt_version: str,
        schema_version: str,
        recognition_status: str,
        parsed: dict[str, Any] | None,
        evidence_status: str | None = None,
        verification_status: str = "unverified",
        region_hash_value: str = "",
    ) -> None:
        canonical = "|".join(
            (
                image_hash,
                preprocessing_version,
                model_id,
                model_config_hash,
                prompt_version,
                schema_version,
                region_hash_value,
            )
        )
        cache_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO vision_cache (
                    cache_id, image_hash, preprocessing_version, model_id,
                    model_config_hash, prompt_version, schema_version, region_hash,
                    recognition_status, parsed_json, evidence_status,
                    verification_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_id) DO UPDATE SET
                    recognition_status = excluded.recognition_status,
                    parsed_json = excluded.parsed_json,
                    evidence_status = excluded.evidence_status,
                    verification_status = excluded.verification_status,
                    last_used_at = CURRENT_TIMESTAMP,
                    use_count = use_count + 1
                """,
                (
                    cache_id,
                    image_hash,
                    preprocessing_version,
                    model_id,
                    model_config_hash,
                    prompt_version,
                    schema_version,
                    region_hash_value,
                    recognition_status,
                    json.dumps(parsed, ensure_ascii=False) if parsed is not None else None,
                    evidence_status,
                    verification_status,
                ),
            )
