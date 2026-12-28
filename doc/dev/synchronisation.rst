.. SPDX-FileCopyrightText: 2026 Univention GmbH
..
.. SPDX-License-Identifier: AGPL-3.0-only

Synchronization to Nubus
========================

The *Kelvin Connector* is the dedicated service that keeps the Kelvin v2
database (``ucsschool-kelvin-rest-api`` PostgreSQL database) consistent with
the authoritative state in Nubus / UDM / LDAP.

It is a separate Python package (``kelvin-connector``, see
``kelvin-connector/``) that runs as its own process next to the Kelvin API.
It does not live inside the FastAPI application.


Why is there a Kelvin Connector?
--------------------------------

* The **Kelvin v2 API** is optimized for fast reads against the Kelvin
  database.
* The **Kelvin database** is a denormalized projection of the authoritative
  state in Nubus (UDM / OpenLDAP). It is *not* the source of truth.
* Direct reads from LDAP at API request time defeats the performance
  goal of v2.
* Writes from Kelvin v1 land in LDAP through UDM REST (legacy path) and must
  still be observable through Kelvin v2 (read-your-writes within v2, and
  cross-version read consistency).
* Direct writes against UDM (bypassing Kelvin, for example from administrators
  using the Univention Management Console (UMC)) must also be reflected in the Kelvin database.

The connector closes this loop by consuming a stream of LDAP change events
from the Provisioning API and applying them to the Kelvin database.

A v2 write doesn't wait for its event: the API stores the result itself, see :ref:`direct-write`.
The event still arrives and is the fallback if that fails.


Components involved
-------------------

.. mermaid::

   sequenceDiagram
       actor v1Client as Kelvin or UMC
       actor Client as HTTP Client
       participant UDM as UDM REST
       participant LDAP as OpenLDAP
       participant Provisioning as Nubus Provisioning Service
       participant Connector as Kelvin Connector
       participant KelvinAPI as Kelvin v2 API (FastAPI)
       participant KelvinDB as Kelvin DB<br/>(PostgreSQL)

       Note over v1Client,LDAP: v1/v2 write path / direct write path in UMC
       v1Client->>UDM: write request
       UDM->>LDAP: persist
       LDAP-->>Provisioning: change event (async)
       Connector->>Provisioning: pull next event
       Connector->>KelvinDB: upsert/delete<br>if valid event
       Connector->>Provisioning: acknowledge event

       Note over Client,KelvinDB: v2 write path
       Client->>KelvinAPI: POST/PUT/PATCH/DELETE /v2/...
       KelvinAPI->>UDM: write request
       UDM->>LDAP: persist
       KelvinAPI->>UDM: read the written object
       KelvinAPI->>KelvinDB: upsert/delete<br>if newer than stored
       KelvinAPI-->>Client: 200 OK / 201 Created / 204 No Content

       Note over Client,KelvinDB: v2 read path
       Client->>KelvinAPI: GET /v2/...
       KelvinAPI->>KelvinDB: read
       KelvinDB-->>KelvinAPI: row
       KelvinAPI-->>Client: 200 OK

The relevant code locations are:

* Connector source: ``kelvin-connector/src/kelvin_connector/``
  (see ``connector.py``, ``consumer.py``, ``sync.py``).
* Storage session and domain models:
  ``ucsschool-objects/src/ucsschool_objects/``
  (see ``core/domain/``, ``core/adapters/sqlalchemy/``,
  ``database_models.py``).
* Domain port used by the connector:
  ``KelvinStorageSession`` / ``KelvinStorageSessionFactory`` /
  ``Manager[T]`` (in ``ucsschool_objects.core.domain.ports``).


Sync architecture
-----------------

The connector is a **pure event → SQL projector**. It never reads back from UDM
or LDAP: the Provisioning events carry the full ``new`` / ``old`` object state,
and the connector only *writes* to the Kelvin DB through the
``ucsschool-objects`` library.

It is structured as three layers (ports-and-adapters), mirroring the rest of the
project:

``connector.py``
   the process entry point (the ``connector`` console script). It reads its
   configuration from the environment, builds the SQLAlchemy engine and
   ``KelvinStorageSessionFactory``, wires up the consumer, and runs
   ``asyncio.run(consumer.consume_loop())``.

``consumer.py``
   event ingestion — ``KelvinConnectorEventHandler`` (relevance filtering and
   dispatch by object type / operation) and ``KelvinConsumerModule`` (the retry
   policy, see `Reliability`_).

``sync.py``
   ``SynchronizationManager`` — the actual Kelvin DB mutations against the
   ``ucsschool-objects`` domain models, each in its own database transaction.

``models.py``
   Pydantic models validating the UDM event payloads.

Nubus interfaces
^^^^^^^^^^^^^^^^

* The connector consumes the **Nubus Provisioning API** through the
  ``provisioning-consumer-lib``. It long-polls the subscription queue for the
  next message and acknowledges each message after processing.
* It uses **neither** the UDM REST API **nor** LDAP directly.

The subscription itself is created out-of-band (not by the connector process) by
``appcenter/includes/setup-provisioning-subscription.sh``, which registers the
``kelvin-connector`` subscription on the Primary. The topics are subscribed in a
deliberate order — ``container/ou``, then ``users/user``, then ``groups/group``
— with ``request_prefill`` enabled to seed the Kelvin DB with the current state.
The prefill sends the topics in this order.
Schools exist before the users and groups that reference them,
and users exist before the groups that list them as members (see ``Group memberships`` below).

.. note::

   The connector only runs on the Primary Directory Node
   (``LDAP_SERVER_TYPE=master``). On other roles its start script sleeps.
   In production it runs as its own container (compose service ``provisioning``);
   in the local dev stack it is the ``connector`` service (see
   :doc:`development`).

Reliability
^^^^^^^^^^^

Each event is processed in its own transaction that rolls back on failure, so no
partial writes survive an error. Delivery reliability is handled by
``KelvinConsumerModule``, which overrides the library default (the default
crashes without acknowledging a failed event, turning any deterministically
failing event into a *poison pill* that halts sync forever). The policy, keyed
on the Provisioning ``num_delivered`` counter (default budget: 3 deliveries):

* **Malformed event** (validation error) → dropped and acknowledged immediately
  (a retry cannot fix it).
* **Other error, budget remaining** → logged at ``ERROR`` and re-raised
  *without* acknowledging; the process exits and is restarted by Docker
  (``restart: unless-stopped``), and Provisioning redelivers the event. This
  absorbs transient DB hiccups and event-ordering races.
* **Other error, budget exhausted** → logged at ``CRITICAL`` with the full
  event, then acknowledged (dropped) and the process restarted. A later event
  touching the same object repairs the dropped state (modify-on-missing
  recreates the object).

.. attention::

   There is **no dead-letter queue**. "Dead-letter handling" is effectively
   "log at ``CRITICAL`` and drop after 3 deliveries, relying on future events to
   repair the object". This retry policy is a stopgap intended to move into the
   provisioning-consumer library upstream.

Events
------

The producer is the Nubus Provisioning service (emitting an event for every UDM
change in LDAP); the sole consumer is this connector. Create / modify / delete
are handled for three object types, plus a special case:

.. list-table::
   :header-rows: 1
   :widths: 2 2 4

   * - Topic
     - Object
     - Handling
   * - ``container/ou``
     - School / OU
     - ``handle_school_{create,modify,delete}``
   * - ``groups/group``
     - School class / workgroup
     - ``handle_group_{create,modify,delete,demote}``
   * - ``groups/group``
     - DC host groups (``OU…-DC-Edukativnetz`` / ``…-Verwaltungsnetz``)
     - ``handle_host_group_*`` — sets a school's
       ``educational_servers`` / ``administrative_servers``
   * - ``users/user``
     - User
     - ``handle_user_{create,modify,delete,demote}``

Not everything is cached. The relevance filter requires a ``ucsschoolRole`` and:

* skips **exam users**,
* skips groups that are neither school classes, workgroups, nor the DC host
  groups above,
* skips groups that can't be synced (per-OU ``Domain Users``, the role groups, ``ouadmins``).

Irrelevant events are acknowledged and skipped.

Event schema
^^^^^^^^^^^^

The payload models live in ``kelvin-connector/src/kelvin_connector/models.py``
(``UserProperties``, ``GroupProperties``, ``SchoolProperties``,
``HostGroupProperties``). Objects are identified by their
``univentionObjectIdentifier`` (a UUID), which becomes the Kelvin DB's ``public_id``.
Each event carries a timestamp and a ``sequence_number`` plus the ``new`` and
``old`` object state. Deletes use a permissive payload that only requires the
identifier and the ``entryCSN``, because a deleted object's remaining fields may be malformed.
Every object state must carry its ``entryCSN``, which UCS 5.2-8 sends in all events.

Two details worth knowing:

* The full UDM properties are stored verbatim except for a denylist
  (``jpegPhoto``, ``password``), so a change to the read-time mapped-property
  configuration needs no resync.
* References (group members, legal wards / guardians, email senders) are
  resolved through a persisted **DN → public_id mapping**. An unresolved
  reference is *skipped with a log line*, not treated as an error — the link is
  established when the referenced object's own event arrives.
  Group members are the exception, see ``Group memberships`` below.

Conflict handling
-----------------

There is **no bidirectional conflict resolution, by design**. The model is
strictly one-directional: LDAP / UDM is the single source of truth, and the
connector only projects that state into the Kelvin DB.

Consequently the effective strategy is **"LDAP always wins" / newest-state-wins
per object**, ordered by the object's ``entryCSN``. When applying a
modify, the connector replaces the object's reference collections wholesale from
the event's full state rather than merging. Simultaneous changes therefore do
not produce a merge or a conflict record: the newest authoritative state
overwrites the row in the Kelvin DB.

Version guard
^^^^^^^^^^^^^

Each handler first claims the object's version in the ``object_version`` table,
in the same transaction as the write (see :doc:`database`),
and skips the event with a log line if the claim fails:

* A create or modify applies only if its ``entryCSN`` is newer than the stored one.
  Redelivered, replayed and out-of-order events therefore can't overwrite a newer state.
* A delete stores a tombstone with the deleted object's last ``entryCSN``
  and removes the row only if the tombstone is newer than the newest version an event delivered,
  see :ref:`deletes-after-a-kelvin-write`.
  Only a create, such as a prefill or a restore from the recycle bin,
  can bring back a deleted object, and only with a newer ``entryCSN``.
* A user or group that loses its school role (``handle_*_demote``) is removed without a tombstone,
  since it still exists in LDAP. It comes back with its next event that carries a school role.
  A demoted user's group links are kept as waiting members,
  because its groups still list it and send no event when it gets the role back.
* A modify event whose ``univentionObjectIdentifier`` changed (a delete and a re-create of the same DN)
  stores a tombstone for the old identifier and claims the new one like a create.
* A DC host group has a version of its own, so its events don't compete with the school's events.
* An object stored before the version guard existed has no version yet;
  its first event stores one.

.. note::

   Because there is no conflict, there is no conflict detection, no conflict log,
   and no customer notification. If a Kelvin DB row ever diverges from LDAP, the
   remedy is a fresh event for that object (or a re-prefill of the subscription),
   not a conflict-resolution workflow.
   A re-prefill sends each object with its current ``entryCSN``,
   so it only replaces rows whose stored version is older.
   To rewrite rows that already have the current version, empty the ``object_version`` table first,
   as the administrator documentation describes for synchronizing all objects again.

Group memberships
^^^^^^^^^^^^^^^^^

A membership is a link between a group and the user's ``school_membership`` for the group's school.
Only group events set these links, from the group's ``users``.
A user event keeps the stored links and ignores the user's ``groups``.
A membership change in LDAP changes the group's ``entryCSN`` but not the user's,
so a user event can be newer than the user's stored version and still carry older memberships,
for example after Kelvin wrote the group directly.

A group can list a member that has no ``school_membership`` for the group's school yet.
This happens when the listener falls behind and sends a class with its final members before their users,
or when a user is added to the school later.
The group event stores such a member in the ``pending_group_member`` table, by DN.
When the user gets the membership, its event links the group and deletes the row.
Each group event replaces the group's waiting members,
so the group's newest state alone decides its links and its waiting members.
A group event reads its members' school memberships and writes its waiting members,
while a user event writes the user's memberships and reads the groups waiting for it.
So that neither misses the other's write when both run at once, for example the connector and a v2 write,
each takes a PostgreSQL advisory lock per member, by DN and by identifier, before it reads:
a user event for the user, a group event for every member it lists, links or has waiting,
and an event that replaces an object for the members of both objects at once.
The members share 1024 locks, so that a large group can't fill PostgreSQL's lock table.
When a user loses a school, its ``school_membership`` and the links to that school's groups are deleted,
and the user waits in these groups again, as their members in LDAP still list it
and change nothing when the user gets the school back.

A v2 user write therefore stores more than the user:
it compares the user's stored links with the user's ``groups`` in UDM after the write,
then fetches each class and workgroup the user joined or left from UDM and stores it through the version guard.
It logs the number of these groups and the time they took (``groups_written``, ``groups_ms``).

.. _direct-write:

Direct write of the v2 API
^^^^^^^^^^^^^^^^^^^^^^^^^^

After a v2 write, ``DirectWriter`` (``kelvin-api/ucsschool/kelvin/direct_write.py``) reads the object from UDM again
and stores it with the connector's ``SynchronizationManager``, so both paths share the mapping and the version guard.
UDM returns neither the new state nor the ``entryCSN`` in its write response, so the additional read can't be avoided.
It searches by ``univentionObjectIdentifier``, as the DN may have changed by a concurrent rename.
Only an object the Kelvin DB doesn't hold yet is read by DN.

A failure is logged as a warning and doesn't fail the request, because LDAP has the change already.
The object's event then updates the Kelvin DB.

Each write logs its result and two durations, also as structured fields:

* ``udm_write_ms``: the part that v1 has as well
* ``direct_write_ms``: what the direct write adds, including ``groups_ms`` for the groups of a user

.. code-block:: text

   user create: direct write stored, udm_write_ms=454.3 direct_write_ms=43.6

The result is one of:

* ``stored``
* ``already stored``: the event was faster
* ``removed``: the object was deleted, by this request or by someone else in the meantime
* ``skipped``: there was nothing to store or remove
* ``failed``

.. _deletes-after-a-kelvin-write:

Deletes after a write through the Kelvin API
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

A v2 write stores the written object in the Kelvin DB right away, with the ``entryCSN`` it reads back from UDM.
That version can be newer than anything the events have delivered for the object.
If the object is deleted outside the Kelvin API before the listener has processed that write,
the listener sends no event for the write, because the object is already gone,
and the delete event carries the last state the listener knew, which is older than the stored version.

So the ``object_version`` table keeps a second version, ``event_csn``:
the newest ``entryCSN`` an event delivered, recorded even when the event itself is outdated.
A write through the Kelvin API doesn't change it.
A delete applies if its tombstone is newer than ``event_csn``, or if no event has delivered a version yet.
Every event of an object precedes its delete event in the queue,
so only a state after the deletion, such as a restore from the recycle bin, can keep an older delete out.
A tombstone that applies replaces both versions, so that a later restore can bring the object back.

A delete through the Kelvin API reads the object's ``entryCSN`` from UDM right before it deletes the object,
then removes the row and stores the tombstone of that version,
so that none of the object's queued events brings it back, not even its create.
If that read fails, or a write finds the object gone from UDM, the version is only marked deleted.
This keeps out the queued modify events, but not a queued create.
If the object has no version yet, for example because it was stored before the version guard existed,
it gets one that is older than every ``entryCSN``.

Storing a user, group or school removes any other stored object of its kind that has its name,
for users and groups its email address, or, for a user, its record UID and source UID, as these are unique in the Kelvin DB.
LDAP keeps names and email addresses unique, so the other object is gone from LDAP,
or renamed by an event still to come, which stores it again.

One case is left: if an object is created through the Kelvin API and deleted outside of it
before the listener has processed the create, the listener sends neither a create nor a delete event.
The object then stays readable through v2 until another object takes its name, email address, or record UID,
until its school is deleted for a group or for a user whose primary school it is,
or until the version 2 database is emptied and all objects are synchronized again.
Synchronizing all objects again without emptying the database doesn't remove it.
A reconciliation service that periodically compares the Kelvin DB with LDAP would cover it.
