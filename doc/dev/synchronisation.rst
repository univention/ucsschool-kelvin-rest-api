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
       Connector->>KelvinDB: store as task
       Connector->>Provisioning: acknowledge event
       Connector->>KelvinDB: process task: upsert/delete

       Note over Client,KelvinDB: v2 read path
       Client->>KelvinAPI: GET /v2/...
       KelvinAPI->>KelvinDB: read
       KelvinDB-->>KelvinAPI: row
       KelvinAPI-->>Client: 200 OK

The relevant code locations are:

* Connector source: ``kelvin-connector/src/kelvin_connector/``
  (see ``ccf_callback.py``, ``connector.py``, ``tasks.py``, ``sync.py``).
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
or LDAP: the Provisioning events carry the full object state, and the connector
only *writes* to the Kelvin DB through the ``ucsschool-objects`` library.

It runs on the Common Connector Framework (CCF).
The CCF fetches the Provisioning messages, stores each one as a task in its own queue,
and calls the connector's Python callback once per task.
The connector image (Docker target ``connector-prod``) is the CCF's ``ccf-python`` image
plus ``kelvin-connector``, ``ucsschool-objects``, and their dependencies.

The callback is structured in layers (ports-and-adapters), mirroring the rest of the
project:

``ccf_callback.py`` and ``connector.py``
   the module that the CCF imports, and its setup function.
   The setup checks the configuration, waits until Kelvin is healthy
   (Kelvin migrates the Kelvin DB on start), and creates the database engine.
   If the setup fails, the CCF logs the reason and retries it every 30 seconds.
   The container stays up.

``ccf_templates/``
   templates that turn a message into the task's ``attrs``: the DN and the UDM properties.
   A delete has empty ``attrs``.

``tasks.py``
   the relevance filter, the dispatch by object type and operation,
   and the mapping of errors to the CCF's results (see `Reliability`_).

``sync.py``
   ``SynchronizationManager``: the actual Kelvin DB mutations against the
   ``ucsschool-objects`` domain models, each in its own database transaction.

``models.py``
   Pydantic models validating the UDM event payloads.

The CCF calls the callback synchronously, but the Kelvin DB is accessed through async SQLAlchemy.
All tasks therefore run on one long-lived event loop in a separate thread (``loop_thread.py``).

Three cases are less obvious:

* **Deletes** use only the object ID and the DN of the task,
  not the CCF's table of known objects (``ccf.old``).
  Objects that an older connector synchronized are missing there.
* **An object without a UCS\@school role** is deleted from the Kelvin DB,
  because it can be a former school user or group.
* **A delete and a quick re-create of the same DN** arrive as a single event,
  and the CCF passes on only the new object.
  Before the connector creates an object,
  it deletes another object that is stored under the same DN.

Configuration
^^^^^^^^^^^^^

The image sets the CCF variables that belong to the callback.
The deployment sets the others, see ``appcenter/compose.jinja``:

* ``PROVISIONING_PASSWORD`` and ``DATABASE_URL`` come from
  ``conf/provisioning/connector.env`` in the app's directory.
  The credentials don't exist yet when the App Center starts the containers.
  The preinst therefore creates an empty file,
  and the join script fills it and recreates the connector container.
* ``UNIQUE_OWNER_ID`` is the host name.
  It binds the ``ccf`` schema to one connector, and any other connector refuses to work on it.
  After renaming the host, run ``kelvin-connector enable --force`` in the container.
* The container runs as the user ``nonroot`` (uid ``65532``).
  ``configure_host`` makes this user the owner of the Kelvin DB secret.

Nubus interfaces
^^^^^^^^^^^^^^^^

* The connector consumes the **Nubus Provisioning API** through the CCF,
  which acknowledges a message as soon as it is stored as a task, before it is processed.
  The CCF's tables live in the schema ``ccf`` of the Kelvin DB, and the CCF migrates them itself.
* It uses **neither** the UDM REST API **nor** LDAP directly.

The subscription itself is created out-of-band (not by the connector process) by
``appcenter/includes/setup-provisioning-subscription.sh``, which registers the
``kelvin-connector`` subscription on the Primary. The topics are subscribed in a
deliberate order — ``container/ou``, then ``groups/group``, then ``users/user``
— so that schools exist before the groups and users that reference them, with
``request_prefill`` enabled to seed the Kelvin DB with the current state.

.. note::

   The connector only runs on the Primary Directory Node
   (``LDAP_SERVER_TYPE=master``). On other roles the setup fails on purpose,
   so the container stays up but idle.
   In production it runs as its own container (compose service ``provisioning``);
   in the local dev stack it is the ``connector`` service (see
   :doc:`development`).

Reliability
^^^^^^^^^^^

Each event is processed in its own transaction that rolls back on failure,
so no partial writes survive an error.
The CCF keeps one pending task per object, and a newer message replaces it.
Errors are handled by their cause:

.. list-table::
   :header-rows: 1
   :widths: 3 2 4

   * - Error
     - CCF result
     - Effect
   * - Invalid data
     - ``PermanentFailure``
     - The task moves to the morgue at once, because a retry can't fix it.
   * - Kelvin DB unavailable
     - ``BlockingFailure``
     - All processing pauses for 30 seconds. The task is then retried without counting an error.
   * - Any other error or a timeout
     - ``UnexpectedFailure``
     - The task is retried three times with a growing delay and then moves to the morgue.

A later event for an object in the morgue repairs its state,
because a modify creates a missing object.

The morgue is the table ``ccf.morgue``.
The ``kelvin-connector`` command in the connector container shows its content and retries tasks:

.. code-block:: console

   $ docker exec <container> kelvin-connector summarize-morgue
   $ docker exec <container> kelvin-connector retry-from-morgue --obj-id <uuid>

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
     - ``handle_group_{create,modify,delete}``
   * - ``groups/group``
     - DC host groups (``OU…-DC-Edukativnetz`` / ``…-Verwaltungsnetz``)
     - ``handle_host_group_*`` — sets a school's
       ``educational_servers`` / ``administrative_servers``
   * - ``users/user``
     - User
     - ``handle_user_{create,modify,delete}``

Not everything is cached. The relevance filter requires a ``ucsschoolRole`` and:

* skips **exam users**,
* skips groups that are neither school classes, workgroups, nor the DC host
  groups above,
* skips groups that can't be synced (per-OU ``Domain Users``, the role groups, ``ouadmins``).

Irrelevant events are skipped.

Event schema
^^^^^^^^^^^^

The payload models live in ``kelvin-connector/src/kelvin_connector/models.py``
(``UserProperties``, ``GroupProperties``, ``SchoolProperties``,
``HostGroupProperties``). Objects are identified by their
``univentionObjectIdentifier`` (a UUID), which becomes the Kelvin DB's ``public_id``.
A create or modify carries the object's new state, a delete only the identifier and the DN.

Two details worth knowing:

* The full UDM properties are stored verbatim except for a denylist
  (``jpegPhoto``, ``password``), so a change to the read-time mapped-property
  configuration needs no resync.
* References (group members, legal wards / guardians, email senders) are
  resolved through a persisted **DN → public_id mapping**. An unresolved
  reference is *skipped with a log line*, not treated as an error — the link is
  established when the referenced object's own event arrives.

Conflict handling
-----------------

There is **no bidirectional conflict resolution, by design**. The model is
strictly one-directional: LDAP / UDM is the single source of truth, and the
connector only projects that state into the Kelvin DB.

Consequently the effective strategy is **"LDAP always wins" / last-event-wins
per object**, ordered by the Provisioning ``sequence_number``. When applying a
modify, the connector replaces the object's reference collections wholesale from
the event's full state rather than merging. Simultaneous changes therefore do
not produce a merge or a conflict record: the latest authoritative event
overwrites the row in the Kelvin DB.

.. note::

   Because there is no conflict, there is no conflict detection, no conflict log,
   and no customer notification. If a Kelvin DB row ever diverges from LDAP, the
   remedy is a fresh event for that object (or a re-prefill of the subscription),
   not a conflict-resolution workflow.
