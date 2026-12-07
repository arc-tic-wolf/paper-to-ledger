"""Typed HTTP client for the unmodified mock accounting system API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class Partner:
    partner_code: str
    name: str
    aliases: list[str]
    registration_no: str


@dataclass
class TaxCode:
    tax_code: str
    rate: float
    label: str


class AccountingAPIClient:
    """Client for http://localhost:8080 (X-API-Key authenticated)."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    def health(self) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{self.base_url}/health")
            resp.raise_for_status()
            return resp.json()

    def get_partners(self) -> list[Partner]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{self.base_url}/partners", headers=self._headers())
            resp.raise_for_status()
            body = resp.json()
            return [
                Partner(
                    partner_code=p["partner_code"],
                    name=p["name"],
                    aliases=p.get("aliases", []),
                    registration_no=p.get("registration_no", ""),
                )
                for p in body["data"]["partners"]
            ]

    def get_tax_codes(self) -> list[TaxCode]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{self.base_url}/tax-codes", headers=self._headers())
            resp.raise_for_status()
            body = resp.json()
            return [
                TaxCode(
                    tax_code=t["tax_code"],
                    rate=float(t["rate"]),
                    label=t["label"],
                )
                for t in body["data"]["tax_codes"]
            ]

    def list_invoices(self) -> list[dict[str, Any]]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{self.base_url}/invoices", headers=self._headers())
            resp.raise_for_status()
            return resp.json()["data"]["invoices"]

    def register_invoice(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/invoices",
                headers=self._headers(),
                json=payload,
            )
            return resp.status_code, resp.json()

    def reset_invoices(self) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.delete(f"{self.base_url}/invoices", headers=self._headers())
            resp.raise_for_status()
            return resp.json()
