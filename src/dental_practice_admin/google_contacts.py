"""Caller ID in a dedicated Google Contacts group, using delegated Workspace access."""

from __future__ import annotations

import json
from itertools import batched
from typing import Any

import httpx2 as httpx
from authlib.oauth2.rfc7523.assertion import sign_jwt_bearer_assertion
from joserfc.jwk import RSAKey

from dental_practice_admin.config import ConfigurationError, Environment, Settings

TOKEN = "https://oauth2.googleapis.com/token"
PEOPLE = "https://people.googleapis.com/v1/"
GROUP = "Principle patients"
OWNER = "principle-caller-id"
FIELDS = "metadata,names,phoneNumbers,memberships,clientData"
Record = dict[str, Any]


async def access_token(settings: Settings) -> str:
    """Exchange a short-lived signed assertion without recording the bearer token."""
    if settings.environment != Environment.PRODUCTION or not settings.google_contacts_user:
        raise ConfigurationError("Caller ID requires production and ADMIN_GOOGLE_CONTACTS_USER")
    path = settings.data_root / "secrets" / "google-contacts.json"
    if not path.is_file():
        raise ConfigurationError("Install the Google Contacts service account key")
    key = json.loads(path.read_bytes())
    assertion = sign_jwt_bearer_assertion(
        RSAKey.import_key(key["private_key"]),
        key["client_email"],
        TOKEN,
        subject=settings.google_contacts_user,
        alg="RS256",
        header={"kid": key["private_key_id"]},
        claims={"scope": "https://www.googleapis.com/auth/contacts"},
    )
    async with httpx.AsyncClient(timeout=30) as client:
        reply = await client.post(
            TOKEN,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
    if not reply.is_success:
        raise RuntimeError(
            f"Google Contacts delegation failed ({reply.status_code}). "
            "Check the Workspace client ID, Contacts scope and phone account."
        )
    return str(reply.json()["access_token"])


async def request(client: httpx.AsyncClient, method: str, path: str, **kwargs: Any) -> Record:
    """Keep names, contact IDs and response bodies out of error reports."""
    try:
        # A bare people:batchGet parses as a URI with scheme "people".
        response = await client.request(method, "./" + path, **kwargs)
    except httpx.HTTPError:
        raise RuntimeError(
            "Google Contacts request interrupted. Preview before retrying."
        ) from None
    if not response.is_success:
        raise RuntimeError(
            f"Google Contacts {method} failed ({response.status_code}). Preview before retrying."
        )
    return dict(response.json())


async def find_group(client: httpx.AsyncClient) -> str:
    """Only group metadata is needed to find the directory."""
    params = {"groupFields": "name,clientData"}
    while True:
        page = await request(client, "GET", "contactGroups", params=params)
        for group in page.get("contactGroups", []):
            if group["name"] != GROUP:
                continue
            if not any(
                d["key"] == OWNER and d["value"] == "1" for d in group.get("clientData", [])
            ):
                raise ValueError("A different group already uses the caller ID group name")
            return str(group["resourceName"])
        if not page.get("nextPageToken"):
            return ""
        params["pageToken"] = page["nextPageToken"]


def verified(response: Record, group: str) -> Record:
    """A contact moved, merged or relabelled by staff must be reviewed before any write."""
    if response.get("status", {}).get("code", 0) or "person" not in response:
        raise ValueError("Incomplete Google Contacts response")
    person: Record = response["person"]
    labels = {
        m["contactGroupMembership"]["contactGroupResourceName"] for m in person["memberships"]
    }
    numbers = [p["value"] for p in person.get("phoneNumbers", [])]
    owned = [d["value"] for d in person.get("clientData", []) if d["key"] == OWNER]
    if (
        len(numbers) != 1
        or numbers != owned
        or group not in labels
        or labels - {group, "contactGroups/myContacts"}
        or len(person["metadata"]["sources"]) != 1
        or person["metadata"]["sources"][0]["type"] != "CONTACT"
        or not person["metadata"]["sources"][0].get("etag")
    ):
        raise ValueError("Review an unowned, merged or edited contact in the caller ID group")
    return person


async def members(client: httpx.AsyncClient, group: str) -> dict[str, Record]:
    """Fetch only members and reject a truncated list before computing deletions."""
    if not group:
        return {}
    details = await request(client, "GET", group, params={"maxMembers": 25000})
    ids = details.get("memberResourceNames", [])
    if len(set(ids)) != details.get("memberCount", 0) or len(ids) != len(set(ids)):
        raise ValueError("Incomplete Google Contacts group")
    result = {}
    for batch in batched(ids, 100, strict=False):
        page = await request(
            client,
            "GET",
            "people:batchGet",
            params={
                "resourceNames": list(batch),
                "personFields": FIELDS,
                "sources": "READ_SOURCE_TYPE_CONTACT",
            },
        )
        people = [verified(row, group) for row in page["responses"]]
        if sorted(p["resourceName"] for p in people) != sorted(batch):
            raise ValueError("Google returned a different set of contacts")
        for person in people:
            number = person["phoneNumbers"][0]["value"]
            if number in result:
                raise ValueError("Duplicate number in caller ID group")
            result[number] = person
    return result


async def reconcile(
    client: httpx.AsyncClient, wanted: dict[str, str], *, apply: bool
) -> dict[str, int]:
    """Plan the whole change before writing. Serialize mutations and remove stale entries last."""
    if not wanted or not all(wanted.values()):
        raise ValueError("Refusing an empty directory or blank caller ID")
    group = await find_group(client)
    current = await members(client, group)
    new = sorted(wanted.keys() - current.keys())
    stale = sorted(current.keys() - wanted.keys())
    renamed = [
        n for n in wanted if n in current and current[n]["names"][0].get("givenName") != wanted[n]
    ]
    counts = {"create": len(new), "rename": len(renamed), "delete": len(stale)}
    if not apply:
        return counts
    if not group:
        created = await request(
            client,
            "POST",
            "contactGroups",
            json={"contactGroup": {"name": GROUP, "clientData": [{"key": OWNER, "value": "1"}]}},
        )
        group = created["resourceName"]
    for chunk in batched(new, 200, strict=False):
        contacts = [
            {
                "contactPerson": {
                    "names": [{"givenName": wanted[n]}],
                    "phoneNumbers": [{"value": n}],
                    "clientData": [{"key": OWNER, "value": n}],
                    "memberships": [
                        {"contactGroupMembership": {"contactGroupResourceName": group}}
                    ],
                }
            }
            for n in chunk
        ]
        reply = await request(
            client,
            "POST",
            "people:batchCreateContacts",
            json={"contacts": contacts, "readMask": FIELDS},
        )
        saved = [verified(row, group) for row in reply.get("createdPeople", [])]
        if sorted(p["phoneNumbers"][0]["value"] for p in saved) != list(chunk):
            raise ValueError("Incomplete Google Contacts creation. Preview before retrying.")
    for number in renamed:
        person = current[number]
        await request(
            client,
            "PATCH",
            person["resourceName"] + ":updateContact",
            params={"updatePersonFields": "names"},
            json={"metadata": person["metadata"], "names": [{"givenName": wanted[number]}]},
        )
    for number in stale:
        await request(client, "DELETE", current[number]["resourceName"] + ":deleteContact")
    return counts


async def sync(settings: Settings, wanted: dict[str, str], *, apply: bool) -> dict[str, int]:
    """Run the scheduled task against the configured phone account."""
    token = await access_token(settings)
    async with httpx.AsyncClient(
        base_url=PEOPLE, timeout=60, headers={"Authorization": "Bearer " + token}
    ) as client:
        return await reconcile(client, wanted, apply=apply)
