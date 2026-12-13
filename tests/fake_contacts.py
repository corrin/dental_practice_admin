"""Stateful People API for managed-group tests."""
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query

Record = dict[str, Any]


class Directory:
    """A phone account with a staff contact outside the managed group."""

    def __init__(self) -> None:
        self.groups: list[Record] = []
        self.people: dict[str, Record] = {"people/staff": {"memberships": []}}
        self.reads: set[str] = set()
        self.writes = 0
        self.extra_count = 0
        self.app = FastAPI()
        self.app.get("/v1/contactGroups")(self.list_groups)
        self.app.post("/v1/contactGroups")(self.add_group)
        self.app.get("/v1/contactGroups/{key}")(self.get_group)
        self.app.get("/v1/people:batchGet")(self.batch_get)
        self.app.post("/v1/people:batchCreateContacts")(self.create)
        self.app.patch("/v1/people/{key}:updateContact")(self.rename)
        self.app.delete("/v1/people/{key}:deleteContact")(self.delete)

    def list_groups(self) -> Record:
        return {"contactGroups": self.groups}

    def add_group(self, body: Record) -> Record:
        group = dict(body["contactGroup"], resourceName=f"contactGroups/{len(self.groups)}")
        self.groups.append(group)
        self.writes += 1
        return group

    def get_group(self, key: int, limit: Annotated[int, Query(alias="maxMembers")]) -> Record:
        group = self.groups[key]
        ids = [name for name, p in self.people.items() if any(
            m["contactGroupMembership"]["contactGroupResourceName"] == group["resourceName"]
            for m in p["memberships"])]
        return {"resourceName": group["resourceName"], "name": group["name"],
                "memberCount": len(ids) + self.extra_count, "memberResourceNames": ids[:limit]}

    def batch_get(self, names: Annotated[list[str], Query(alias="resourceNames")]) -> Record:
        self.reads.update(names)
        return {"responses": [{"person": self.people[n]} for n in names]}

    def create(self, body: Record) -> Record:
        if len(body["contacts"]) > 200:
            raise HTTPException(400)
        saved = []
        for entry in body["contacts"]:
            self.writes += 1
            name = f"people/{self.writes}"
            person = dict(entry["contactPerson"], resourceName=name,
                          metadata={"sources": [{"type": "CONTACT", "etag": name}]})
            self.people[name] = person
            saved.append({"person": person})
        return {"createdPeople": saved}

    def rename(self, key: str, body: Record,
               mask: Annotated[str, Query(alias="updatePersonFields")]) -> Record:
        person = self.people["people/" + key]
        if mask != "names" or person["metadata"] != body["metadata"]:
            raise HTTPException(400)
        self.writes += 1
        person["names"] = body["names"]
        return person

    def delete(self, key: str) -> Record:
        self.writes += 1
        del self.people["people/" + key]
        return {}


app = Directory().app
