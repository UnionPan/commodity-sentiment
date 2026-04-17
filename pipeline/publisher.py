"""
pipeline/publisher.py — Pub/Sub publisher with a local dry-run fallback.

In RUN_MODE=local, messages are just printed/logged rather than sent to GCP.
In RUN_MODE=gcp, they go to the real Pub/Sub topic.

This design means the entire pipeline can be exercised locally with zero
GCP calls — useful for rapid iteration on NLP and aggregation logic.
"""

import json
from typing import Any

import config
from config import get_logger

log = get_logger("publisher")


class PubSubPublisher:
    def __init__(self, topic_id: str | None = None):
        self.topic_id = topic_id or config.PUBSUB_TOPIC_RAW
        self._client = None
        self._topic_path = None

        if config.RUN_MODE == "gcp":
            self._init_gcp_client()

    def _init_gcp_client(self):
        from google.cloud import pubsub_v1
        self._client = pubsub_v1.PublisherClient()
        self._topic_path = self._client.topic_path(
            config.GCP_PROJECT_ID, self.topic_id
        )
        log.info(f"Pub/Sub publisher connected to {self._topic_path}")

    def publish(self, payload: dict[str, Any]) -> str | None:
        """
        Publish a single message. Returns message ID (GCP) or None (local).
        Payload is JSON-serialized automatically.
        """
        data = json.dumps(payload, default=str).encode("utf-8")

        if config.RUN_MODE == "local":
            log.info(f"[DRY-RUN] → topic:{self.topic_id} | {len(data)} bytes")
            log.debug(f"  payload: {payload}")
            return None

        future = self._client.publish(self._topic_path, data=data)
        msg_id = future.result(timeout=10)
        log.debug(f"Published msg_id={msg_id} to {self.topic_id}")
        return msg_id

    def publish_batch(self, payloads: list[dict[str, Any]]) -> list[str | None]:
        return [self.publish(p) for p in payloads]
