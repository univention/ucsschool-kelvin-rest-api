.. SPDX-FileCopyrightText: 2026 Univention GmbH
.. SPDX-License-Identifier: AGPL-3.0-only

.. :changelog:

.. The file can be read on the installed system at https://FQDN/ucsschool/kelvin/changelog

Changelog
=========

v6.0.0 (TBD)
------------
This is a major release of the UCS\@school Kelvin REST API application.
The Docker container takes the UCR variables that the Kelvin REST API uses from the host,
and values of these variables that are set inside the container with ``ucr set`` no longer take effect.

.. important::

   At the first start after the upgrade,
   every synchronized UCR variable takes its value from the host, see :ref:`configuration-host-ucr`.
   A value in the container that differs from the host is overwritten,
   and a variable that isn't set on the host is unset in the container.
   Earlier versions of this manual said to set some of these variables inside the container,
   for example ``ucsschool/validation/logging/backupcount`` or ``ucsschool/username/max_length``.

   Variables that are set on the host, but weren't copied into the container before, take effect as well.
   The variables below ``ucsschool/ldap/default/container/`` and ``ucsschool/ldap/default/groupprefix/``
   set the names of the containers and groups that the Kelvin REST API searches and creates.
   If the host sets them to values other than the defaults,
   the Kelvin REST API uses these names from then on, also for schools whose objects it created with the default names.

   The upgrade aborts if it would overwrite a value that is set inside the container, and lists these variables.
   :ref:`upgrade-to-6` describes how to keep the values of the container or to take the values of the host.

.. important::

   Kelvin instances before version 6.0.0 ignore the ``roles`` parameter of the version 2 user search
   and answer with all users, without an error.
   Upgrade all Kelvin instances in the domain before clients use the ``roles`` parameter.

.. important::

   Update the UCS host to at least UCS ``5.2-8`` before installing or upgrading the app.

* Improved (version 2 API only): A client that reads an object right after writing it gets the state it has written.
  The Kelvin REST API stores the result of a ``POST``, ``PUT``, ``PATCH``, or ``DELETE`` request in the Kelvin DB before it answers,
  including the classes and workgroups that a user joined or left with the request.
  Before, it took a moment until the version 2 API returned the change.
  Changes made outside the version 2 API still arrive with this delay, see :ref:`Read your own writes and eventual consistency <overview-v2-consistency>`.
  Each write request takes longer, because the object is read from UDM again and stored:
  about 15 to 115 milliseconds on a small test system without load,
  and more if a user joins or leaves several or large groups.
  The log contains the duration of both parts for each write request as ``udm_write_ms`` and ``direct_write_ms`` (Issue #299).
* Changed: The UCS host must be updated to at least UCS ``5.2-8``.
  The Kelvin Connector applies the changes of an object in the order of the object's ``entryCSN``,
  which the Provisioning Service sends in its events from this version on.
  An event that is older than the state in the Kelvin DB is ignored,
  so a late or repeated event no longer overwrites a newer state or brings back a deleted object.
  The version 2 database doesn't have to be synchronized again after the upgrade:
  an object stored before is protected from its first change after the upgrade on.
  Synchronizing all objects again now needs an additional command that removes the stored versions,
  see :ref:`configuration-provisioning-resync` (Issue #299).
* Changed: The UCR variables of the host that the Kelvin REST API uses are synchronized into the Docker container every time the container starts,
  including restarts, reinitializations, and upgrades of the app.
  Before, the join script copied only some of them once, and an upgrade restored outdated values.
  Copying the synchronized UCR variables into the container manually, for example with hook scripts, is no longer necessary.
  A change of such a variable on the host takes effect after a restart of the app.
  Installing or upgrading the app aborts if one of the files :file:`/etc/univention/base*.conf` is missing on the host.
  See :ref:`configuration-host-ucr` (:uv:bug:`52934`).
* Added: An upgrade from a version before 6.0.0 aborts if the synchronization would overwrite the value of a synchronized UCR variable that is set inside the container,
  and lists these variables.
  This includes an empty ``ucsschool/validation/username/windows-check``,
  which turns the check for Windows reserved names off, while the variable unset on the host turns it on.
  Setting the UCR variable ``ucsschool/kelvin/accept-host-ucr-sync`` to ``yes`` on the host lets the upgrade overwrite them.
  See :ref:`upgrade-to-6` (:uv:bug:`52934`).
* Added (development and debugging only): Setting the environment variable ``SKIP_UCSSCHOOL_KELVIN_HOST_UCR_SYNC`` starts the Docker container without synchronizing the UCR variables of the host,
  even to an empty value, unless the value is ``false``, ``no``, ``0`` or ``off``, ignoring case, and the log warns about the skip (:uv:bug:`52934`).
* Improved: Setting the environment variable ``SKIP_UCSSCHOOL_KELVIN_DB_MIGRATION`` skips the migration of the Kelvin DB at the start of the Docker container,
  even to an empty value, unless the value is ``false``, ``no``, ``0`` or ``off``, ignoring case, and the log warns about the skip.
  Before, only the value ``true`` skipped the migration (:uv:bug:`52934`).
* Changed: An empty value of the UCR variable ``ucsschool/validation/logging/enabled`` disables the validation logging,
  as any other value that isn't true does.
  Before, an empty value enabled it (:uv:bug:`52934`).
* Changed: On a single server, creating a school no longer sets the UCR variable ``dhcpd/ldap/base`` in the Docker container.
  If the host doesn't set it, the DHCP server object of the host isn't moved into the DHCP service of the new school,
  and the Kelvin REST API logs a warning.
  Create the first school of a single server on the host instead.
  The parameter ``alter_dhcpd_base`` no longer changes ``dhcpd/ldap/base``,
  and setting it to ``false`` only suppresses the warning, see :ref:`configuration-host-ucr` (:uv:bug:`52934`).
* Fixed: Creating a school no longer adds the role of a single server to the Primary Directory Node if the host doesn't set the UCR variable ``ucsschool/singlemaster``,
  as on a multi-server domain.
  Before, the empty value that the join script copied into the container hid the error (:uv:bug:`52934`).
* Changed: Searches with many results are answered faster.
  The Kelvin REST API runs the Python garbage collector less often
  and no longer scans the objects created during startup.
  Listing 3550 users with the version 2 API takes 40 % less time.
  Each worker can need up to about 20 % more memory for large listings with the version 1 API.
* Fixed (version 2 API only): The user search ignored the ``roles`` parameter and returned all users.
  The parameter can be repeated,
  and a user matches when they have each given role, at any of their schools.
  ``teacher`` without ``staff`` excludes the users who are also staff,
  and ``staff`` without ``teacher`` excludes the users who are also teachers,
  so the combinations that the version 1 API accepts return the same users,
  unless a user's ``ucsschool_roles`` entries contradict their LDAP object classes,
  see :ref:`searching by role <users-search-roles>`.
  The version 2 API also accepts every other combination
  and returns an empty list for a combination that no user can have.
  An unknown role is rejected with the status code ``422``.
* Improved (version 2 API only): The library that stores objects in the Kelvin DB
  links the members of a group to their membership in the group's new school
  when a change sets another school for the group.
  The Kelvin REST API doesn't allow changing the school of a group,
  so this only guards against changes made outside UCS@school (Issue #224).
* Changed (version 2 API only): The library that stores objects in the Kelvin DB
  distinguishes an object that doesn't exist
  from a missing object that a stored object refers to.
  Changing a group now fails, as creating one already did,
  if a member has no membership in the group's school (Issue #224).

v5.0.0 (2026-11-12)
-------------------
.. important::

   This release updates the dependencies of the Kelvin REST API to fix security issues.
   Future releases will update dependencies regularly.
   Python hooks that use Pydantic or ``httpx`` directly might have to be adapted.
   Check that your Python hooks for the version 1 API still work.

   This release changes the OpenAPI documents and the body of responses with status code ``422``.
   Clients generated from the OpenAPI documents or evaluating validation errors may have to be adapted.

   This release changes the content of the access token.
   Tokens issued before the update are rejected with status code ``401``,
   so clients have to request a new token after the update.

* Breaking change: Security updates: The Kelvin REST API and its Python hooks run with Pydantic 2 and FastAPI 0.143
  instead of Pydantic 1 and FastAPI 0.97.
  Hooks that use Pydantic 1 directly, the Kelvin REST API's models,
  or ``httpx`` have to be adapted.
  Pydantic 1 code keeps working with ``import pydantic.v1 as pydantic``.
  ``httpx2`` replaces the unmaintained ``httpx`` with the same API,
  so ``httpx`` code keeps working with ``import httpx2 as httpx``.
  The following table lists the updated dependencies:

  .. list-table:: Updated dependencies
     :header-rows: 1

     * - Package
       - Version
     * - alembic
       - 1.18.4 -> 1.20.0
     * - asgi-correlation-id
       - 4.3.4 -> 5.0.1
     * - cachetools
       - 7.1.1 -> 7.2.1
     * - colorlog
       - 6.10.1 -> 6.12.0
     * - FastAPI
       - 0.97.0 -> 0.143.0
     * - gunicorn
       - 26.0.0 -> 26.2.0
     * - httpx2
       - added, 2.13.1
     * - jsonpatch
       - 1.33 -> 1.34
     * - orjson
       - 3.11.8 -> 3.13.0
     * - pip
       - 26.1.1 -> 26.2.2
     * - psycopg
       - 3.3.4 -> 3.3.6
     * - pyasn1
       - 0.6.3 -> 0.6.4
     * - Pydantic
       - 1.10.26 -> 2.14.0
     * - pydantic-settings
       - added, 2.15.0
     * - PyJWT
       - 2.9.0 -> 2.15.1
     * - python-ldap
       - 3.4.5 -> 3.4.8
     * - python-multipart
       - 0.0.27 -> 0.0.32
     * - requests
       - 2.33.1 -> 2.34.2
     * - ruamel.yaml
       - 0.17.40 -> 0.19.1
     * - SQLAlchemy
       - 2.0.49 -> 2.1.4
     * - Starlette
       - 0.27.0 -> 1.7.0
     * - tenacity
       - 9.1.4 -> 9.2.1
     * - udm-rest-client
       - 1.3.2 -> 1.4.0
     * - uvicorn
       - 0.46.0 -> 0.54.0
* Changed: Security updates: The Docker images of the Kelvin REST API and the Kelvin connector contain the current UCS errata updates and ``certifi`` 2026.10.23.
  This fixes CVE-2026-111497 in ``brotli`` and removes the distrusted eMudhra root certificates (GHSA-6q48-6c7w-9gw2, DLA-4845-1).
  The containers use the certificates of the UCS system, so install the errata update of ``ca-certificates`` on the UCS system as well.
* Breaking change: The OpenAPI documents follow OpenAPI 3.1 instead of 3.0.
  A property that accepts ``null`` is documented as ``anyOf`` with ``{"type": "null"}`` instead of with ``nullable: true``.
* Breaking change: A response with status code ``422`` still reports each validation error with the keys ``type``, ``loc``, and ``msg``,
  but their values have changed, for example ``"type": "missing"`` and ``"msg": "Field required"``
  instead of ``"type": "value_error.missing"`` and ``"msg": "field required"``.
  Messages of the Kelvin REST API's checks start with ``Value error,``.
* Breaking change: The validation of requests is stricter.
  A boolean is no longer accepted for a string property, for example ``"record_uid": true``,
  and ``udm_properties``, ``school_classes``, and ``workgroups`` only accept an object, no longer an empty string or a list.
  These requests are answered with status code ``422``.
* Breaking change: The ``sub`` claim of the access token contains the username as a string, as RFC 7519 requires.
  The other user information, ``kelvin_admin``, ``kelvin_reader``, ``schools``, and ``roles``, moved from ``sub`` to claims of their own.
  Clients that only send the token, like the Kelvin REST API client, don't need any change.
  Scripts that decode the token and read ``sub`` have to read these claims instead.
* Added (version 2 API only): The searches of users, schools, school classes, work groups, and roles return their results page by page when the ``limit`` parameter is given.
  The response body is then the list of the objects of one page,
  and the ``Link`` response header holds the URLs of the ``first``, ``prev``, ``next``, and ``last`` page.
  The pages are addressed by an opaque cursor in those URLs.
  Without ``limit``, the searches return all results as a plain list, as before.
* Fixed (version 2 API only): The user search ignored the ``ucsschool_roles`` parameter and returned all users.
  As in the version 1 API, the parameter may be repeated, all values must match, ``*`` is a wildcard, and the search is case-insensitive.
  Only entries with the context type ``school`` match, for example ``teacher:school:DEMOSCHOOL``,
  because the version 2 API doesn't store other entries.
  A value with another context type, for example ``teacher:exam:DEMOSCHOOL``, is rejected with the status code ``422``.
  A search accepts at most 20 different values.
* Fixed (version 2 API only): Users showed an entry of their ``ucsschool_roles`` with another context type as a role at that school,
  for example ``teacher:mycontext:DEMOSCHOOL`` as ``teacher:school:DEMOSCHOOL`` and the role ``teacher``.
  The Kelvin connector now stores only the entries with the context type ``school``.
  Users that are already stored are corrected with their next change.
  To correct all users at once, synchronize all objects again as described in :ref:`configuration-provisioning-resync`.
* Fixed (version 2 API only): Users, schools, school classes, and work groups whose ``univentionObjectIdentifier`` is a ``UUID v1`` were missing from the version 2 API.
  The Kelvin connector only accepted ``UUID v4`` and discarded the changes of these objects.
  It now accepts ``UUID v1 and v4``, as UDM does.
  A missing object appears with its next change.
  To add all missing objects at once, synchronize all objects again as described in :ref:`configuration-provisioning-resync`.
* Fixed (version 2 API only): Deleting an object and right away creating one with the same name,
  for example a school, made the Kelvin connector restart three times and drop the change,
  and the version 2 API kept the deleted object.
  The Kelvin connector now removes the deleted object before it adds the new one.
  On a system that was affected before the update, the deleted object stays in the version 2 database.
  To remove it, empty the version 2 database and synchronize all objects again
  as described in :ref:`configuration-provisioning-empty-database`.

v4.1.0 (2026-10-01)
-------------------
.. important::

   This release changes the schema of the Kelvin DB.
   All Kelvin instances in a domain share one database,
   and instances that aren't upgraded yet answer ``/v2`` requests with status code ``503``,
   so upgrade all instances together.
   The version 1 API is unaffected.

* Added (version 2 API only): The ``name`` parameter of the user, school class, and work group searches accepts more than one value,
  for example ``?name=alice&name=bob`` or ``?school=DEMOSCHOOL&name=1a&name=2b``.
  Retrieving a set of objects this way is considerably faster than requesting them one by one,
  because the whole set is read in one request and one database query.
  Every value is matched the same way as a single ``name``: case-insensitively, with ``*`` as a wildcard,
  and for groups without the school prefix.
  The length of a URL is limited, which caps one request at a few hundred names;
  larger sets have to be split over several requests.
* Added (version 2 API only): The school class and work group searches accept ``?exclude=users``, which leaves the members out of every returned group.
  Listing the groups of a school this way is considerably faster, because loading the members and building their URLs is most of what such a listing costs.
  An excluded ``users`` property is returned as ``null`` rather than as an empty list, so it cannot be mistaken for a group without members.
  Such an object must not be sent back unchanged with ``PUT``, which would remove all members; use ``PATCH`` without ``users`` instead.
  Without the parameter, and on ``GET /v2/classes/<school>/<name>`` and ``GET /v2/workgroups/<school>/<name>``, the members are returned as before.
* Changed: The Kelvin REST API checks the schema of the Kelvin DB at startup and doesn't start if it doesn't match the installed version.
  Before, only the first ``/v2`` request noticed the mismatch.
* Changed: ``/health`` also checks that the Kelvin DB is reachable and that its schema matches the installed version, and answers with status code ``503`` otherwise.
  The check uses a connection of its own, so a high load on the API can't make it fail.
* Fixed (version 2 API only): ``GET /v2/users/<username>`` required the exact capitalization of the username, while the search for the same name did not, and version 1 does not either.
  The username is now matched case-insensitively on both endpoints.
* Fixed (version 2 API only): ``GET /v2/classes/<school>/<name>`` and ``GET /v2/workgroups/<school>/<name>`` treated ``*`` in the name as a wildcard and could return a different group than the one asked for.
  The name is now matched exactly, as in version 1, and still case-insensitively.
* Fixed (version 2 API only): Several read endpoints queried the Kelvin DB in ways no index covered, so each request scanned a table in full.
  Six indexes were added, which noticeably reduces the response time of these endpoints on domains with many users.
  Affected are ``GET /v2/users/<username>``, ``GET /v2/users/``, fetching and searching users and groups by name,
  and searching for school classes and work groups by school (``GET /v2/classes/?school=…`` and ``GET /v2/workgroups/?school=…``).
* Fixed (version 2 API only): Every ``/v2`` request created a new database connection pool to check that the schema of the Kelvin DB matches the installed version.
  The check now uses the connection pool of the application, which saves time on every request and lowers the number of connections to the database.
* Fixed (version 2 API only): After a restart of PostgreSQL, the next requests of the Kelvin REST API and of the Kelvin connector failed with a connection error.
  Connections are now tested before use and replaced if the database has closed them.

v4.0.2 (2026-09-08)
-------------------
* Fixed: The OpenAPI schema declared properties that the API can answer with ``null`` as if they always held a value.
  For example, ``birthday`` of a user was documented as a date string, while a user without a birthday is returned as ``"birthday": null``.
  Every property that can be ``null`` is now marked ``nullable`` in the schema.
  The responses themselves are unchanged; only the schema, and therefore code generated from it, is affected (:uv:bug:`59807`).
* Fixed: A ``PATCH`` request that explicitly set ``name`` of a school class or a work group to ``null`` renamed the object to ``<school>-None`` instead of being rejected.
  Such a request is now answered with status code ``422``, as it already was for the corresponding properties of a user (:uv:bug:`59807`).
* Changed: The schema no longer documents ``users`` of a school class or a work group ``PATCH`` request as ``nullable``.
  Passing ``null`` there remains deprecated and ignored as before; it is only no longer advertised as a supported value (:uv:bug:`59807`).

v4.0.1 (2026-09-01)
-------------------
* Fixed: Changing the school of a user could fail with an error if the DN of the user's primary group was stored with a different capitalization in the user's group memberships than in its ``primaryGroup`` attribute.
  The user had already been moved at that point, which left it in an inconsistent state.
  The primary group is now removed from the group memberships regardless of the case of the DN (:uv:bug:`59780`).

v4.0.0 (2026-07-27)
-------------------
This is a major release of the UCS\@school Kelvin REST API application that introduces the version 2 of the Kelvin API as a **preview** alongside the unchanged version 1 API.

.. important::

   The version 2 API is a **preview and not intended for production use**.
   Version 1 remains the stable, maintained and recommended API for production.
   Version 1 is unaffected by the changes described below and continues to work as before.
   Unless a difference is noted here, the version 2 API behaves like version 1.

* Added: Version 2 of the Kelvin API. Unlike version 1, which reads every request live from LDAP/UDM, version 2 serves read and search requests from a PostgreSQL-backed database (the *Kelvin DB*) that is kept in sync via the Provisioning Service API. This improves performance for read-heavy workloads and gives more control over indexing and data integrity, at the cost of new infrastructure and eventual consistency.
* Added: A new Kelvin connector that subscribes to the Provisioning Service API and mirrors schools, groups and users into the Kelvin DB that backs the version 2 API. The connector currently runs only on the Primary Directory Node. Consequently, for the version 2 API to work on a Backup Directory Node, Kelvin must also be installed on the Primary Directory Node.
* Added: Versioned API routing for ``/ucsschool/kelvin/v1`` and ``/ucsschool/kelvin/v2`` with separate OpenAPI documents and docs endpoints. The service docs at ``/ucsschool/kelvin/docs`` now provide a landing page to switch between both API versions.
* Changed: New dependencies are required for version 2. The UCS host must be updated to at least UCS ``5.2-6 errata515``. PostgreSQL is installed automatically as an app dependency, and the **Provisioning Service** app must be present in the domain. The Provisioning Service is *not* installed automatically; Kelvin's ``preinst`` checks for it and aborts the installation or upgrade early with an actionable message if it is missing. Please read the section "Upgrade instructions" below for further advice.
* Added: New configuration options for the version 2 stack, covering the Kelvin DB connection and the Provisioning Service API subscription used to keep it in sync.
* **Breaking change (version 2 endpoints only):** Python hooks are **not** executed on read requests in version 2. Write hooks still run for now but may be removed in a future release. Version 1 continues to run all hooks as before.
* Fixed: The join script failed silently to copy the host's UCR variables into the Docker container.
* Note: Reads in version 2 are eventually consistent. After a write it can take a moment (usually in the range of 1 to 2 seconds) for the Kelvin DB to reflect the change.
* Known issue: The log level of the Kelvin connector cannot be adjusted yet.
* Known issue: There is no dedicated way to check whether the initial synchronization has finished. As a workaround, either create a new user and wait until it appears in the version 2 API — because the synchronization is ordered, all previously existing objects are present once the new user shows up — or watch the connector logs with ``docker logs ucsschool-kelvin-rest-api_provisioning_1`` and wait until there are periods where no new events are received.

**Upgrade instructions**

Before installing or upgrading Kelvin to version 4, update the UCS host to at least UCS ``5.2-6 errata515``.

The Provisioning Service app must be installed on the Primary Directory Node **and** on the same system on which the Kelvin API is or will be running.
Complete the Provisioning Service app installation on those systems before installing or updating Kelvin, for example, using the following command:

.. code-block:: console

    $ univention-app install provisioning-service

PostgreSQL is pulled in automatically as an app dependency. If the Provisioning Service is not present, the Kelvin installation or upgrade aborts early with a message describing the missing dependency.

Make sure there is enough free storage before upgrading. In our tests, the Kelvin DB requires around 1 GB of additional storage per 150,000 users in steady state. During the upgrade you should have around 10 GB free per 150,000 users to accommodate the initial synchronization and the logs it produces.

After the installation, the connector performs an initial synchronization of all existing schools, groups and users into the Kelvin DB. This runs in the background and can take a while, especially in large environments. The version 2 API only returns complete results once this initial synchronization has finished.

v3.3.1 (2026-07-02)
-------------------
* Fixed: After a restart of the LDAP server, the first login request could be delayed by several seconds because the LDAP library waited before every reconnection attempt, including the first one.
  The first reconnection attempt is now performed immediately, so a stale connection to an already-reachable LDAP server reconnects without delay (:uv:bug:`58263`).

v3.3.0 (2026-06-02)
-------------------
* Changed the application Docker base image from Alpine to the standard UCS base image (Issue :spelling:ignore:`univention/dev/education/ucsschool-kelvin-rest-api#147`).
* Added: Users who are members of the group ``ucsschool-kelvin-rest-api-readers`` are now able to access read endpoints of the Kelvin API.
  Access to ``HEAD`` and ``GET`` requests will be accepted, while ``POST``, ``PATCH``, ``PUT`` and ``DELETE`` requests will be rejected with status code ``401``.
  (Issue :spelling:ignore:`univention/dev/education/ucsschool-kelvin-rest-api#186`).

v3.2.0 (2026-02-10)
-------------------
* Fixed: Kelvin sometimes failed to create a school when installed on a backup directory node (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#89`).
* Added: On upgrade or installation, it is now verified that the required Docker logging driver ``journald`` is active. If a custom logging solution is used, this check can be disabled by setting the UCR-V ``ucsschool/kelvin/accept-custom-log-driver`` to yes. (:uv:bug:`58934`, Issue :spelling:ignore:`univention/dev/ucs#3298`).

v3.1.2 (2026-01-14)
-------------------
* Fixed filtering users by school-admin role (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#161`).
* Fixed a rare concurrency problem which could happen when the App is stopped or restarted while an ``update_openapi_client`` process still runs. (Issue :spelling:ignore:`univention/dev/education/ucsschool-kelvin-rest-api#176`)
* Retry group removal when it fails while changing the school of a user (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#174`).
* Fixed: When removing a users group memberships during a school change, Kelvin now modifies the user instead of modifying each individual group.
  This is more resilient when modifications are done in parallel (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#169`).
* Fixed: Log entries now capture actual client IP addresses instead of reverse proxy IP addresses (Issue :spelling:ignore:`univention/dev/education/ucsschool-kelvin-rest-api#175`)

v3.1.1 (2025-10-07)
-------------------

* Fixed: A behavioral regression has been removed. When using the PATCH method and a import schema, the value is now
  removed again when setting ``None``. In versions 3.0.0 and 3.1.0, the schema was incorrectly re-evaluated
  and the attribute was filled with a value according to the schema
  (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#162`).

v3.1.0 (2025-09-25)
-------------------
* API behavior has been simplified: Attributes legal_guardians and legal_wards will always be present on returned user resources.
  The value of these attributes will be empty JSON arrays when the user does not have the required role (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#164`).
* Fixed: An undocumented and redundant attribute named ``user_type`` that was introduced with 3.0.0 has been removed (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#164`).

v3.0.0 (2025-09-02)
-------------------
* Fixed: Use ``stdout`` to fix problems with logrotate.
  As part of this change the init system in the container has been removed.
  Logs are still duplicated to the old ``http.log``,
  but can now also be viewed with ``univention-app logs ucsschool-kelvin-rest-api`` or
  ``journalctl APP_NAME=ucsschool-kelvin-rest-api``.
  The log rotate of ``http.log`` is now handled by the UCS host system (:uv:bug:`56048`).
* Fixed: Certificates are now mounted from the UCS host system (:uv:bug:`51728`).
* Fixed: Error when creating a new school in a single-server environment (:uv:bug:`58448`).
* Fixed: Getting a school that was created with the setting to not create noneducational objects (UCR-V ``ucsschool/ldap/noneducational/create/objects`` is set to false) (:uv:bug:`57261`).
* Fixed: School admins are now fully supported in kelvin (:uv:bug:`54051`).
* Feature: Add legal guardian role to Kelvin (Issue :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#154`).

v2.0.0 (2025-03-14)
-------------------
* The Kelvin API now validates user names by default to avoid that they contain Windows reserved names (Issue :spelling:ignore:`univention/ucsschool#1052`).
  See `Microsoft Documentation <https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file>`_ for more information about the affected reserved names.
* Removed dependency on internal OPA service. No changes in behavior (Issue  :spelling:ignore:`univention/components/ucsschool-kelvin-rest-api#145`).

v1.10.3 (2024-12-09)
--------------------
* Fixed: The patch endpoint for school classes and work groups now accepts an empty list to clear all members (:uv:bug:`57771`).

v1.10.2 (2024-10-07)
--------------------
* Fixed: When restarting the OPA service, a crash was possible when the API is under high load (:uv:bug:`57000`).

v1.10.1 (2024-07-25)
--------------------
* Fixed a bug that would lead to misleading log messages when changing the password hashes of a user (:uv:bug:`56590`).
* Swagger UI dependencies are now served statically instead of using CDNs (:uv:bug:`56314`).

v1.10.0 (2024-03-05)
--------------------
* Changed: The API base url, for example the portal link, now redirects to the OpenAPI docs page (:uv:bug:`55556`).
* Fix: The HEAD endpoint for schools could return an outdated result due to a caching issue (Issue #108).
* Fix: The GET endpoint for schools does now return "None" for non-existing file servers instead of raising an error (Issue #137).

v1.9.0 (2023-10-17)
-------------------
* The hostname for objects in the Kelvin API is no longer case sensitive (:uv:bug:`54305`).
* The UCS\@school Kelvin REST API UCS\@school app can now only be installed if the UCS\@school app is locally installed. (:uv:bug:`54333`).
* Fixed a cache issue where a correct object URL could still lead to a 404 response (:uv:bug:`56699`).
* Disable OPA telemetry (:uv:bug:`56193`).

v1.8.10 (2023-08-24)
--------------------
* Re-enable username validation checks for creation and modification of users (Issue #98).
* Remove all old school groups from user when removed from a school (:uv:bug:`56121`).
* Automatically add all school groups to user when added to a school (:uv:bug:`56121`).
* The UCR-V ``ucsschool/validation/username/windows-check`` is used during username validation (:uv:bug:`56152`)

v1.8.9 (2023-05-19)
-------------------
* Fix group membership when removing admins from schools (:uv:bug:`55986`).
* Update upstream dependencies to fix security vulnerability (:uv:bug:`56097`).

v1.8.8 (2023-05-04)
-------------------
* Validate usernames to avoid Windows reserved names (:uv:bug:`53519`).
* Return HTTP 404 for non existing roles, instead of 422 (Issue #83).

v1.8.7 (2023-03-30)
-------------------
* Prevent logging of sensitive information, such as passwords, in the OPA log (Issue #71).

v1.8.6 (2023-03-07)
-------------------
* Fix error in ``udm_properties`` check for school classes (Issue #72).
* The script ``update_openapi_client`` no longer fails due to multiple ``jar``-files (Issue id-broker-plugin#17).
* UCS\@school lib hooks were not called when the UCS\@school Kelvin REST API was called. This has been fixed (Issue #61).

v1.8.5 (2023-02-22)
-------------------
* Fix ``h11._util.LocalProtocolError: Can't send data when our state is ERROR`` traceback (:uv:bug:`55730`).
* General performance improvements, with focus on object existence, searches and user creation (Issue #56).
* Upgrade to Python 3.11 (Issue #56).

v1.8.4 (2023-02-16)
-------------------
* Security fix in login (Issue #64).

v1.8.3 (2023-01-16)
-------------------
* Unhandled exceptions are logged (:uv:bug:`55114`).
* Move operations succeed, when a language header is set.

v1.8.2 (2022-12-20)
-------------------
* Speed up validation when creating or changing users (:uv:bug:`55384`).
* Use the LDAP client library ``uldap3`` instead of a custom implementation to get better support and improved performance during direct LDAP calls (Issue #50).

v1.8.1 (2022-12-07)
-------------------
* Compare OU names case insensitive (:uv:bug:`55472`).
* Calculate group names using OU names from LDAP (:uv:bug:`55456`).
* Fixed: Setting UCS\@school roles with context type school in PATCH led to inconsistent UCS\@school Users (Issue #47).

v1.8.0 (2022-11-11)
-------------------
* Add support for arbitrary context types for users (:uv:bug:`55355`).
* Added a configuration option to enable the evaluation of password policies when creating UCS\@school users (:uv:bug:`55408`).
* Internal: Added option to check password policies when creating or modifying users (:uv:bug:`55393`).
* Added the possibility to send an Accept-Language header with each request.
* All forwarded UDM errors are now structured the same way as FastAPI validation errors (Issue #30).
* Fixed handling of role strings attribute if schools attribute is empty.

v1.7.0 (2022-07-18)
-------------------
* **Breaking change for UCS\@school Kelvin REST API clients below ``1.7.0``**: Add work group support in user resource (:uv:bug:`54891`).
* Allow the creation of school classes without share (:uv:bug:`54875`).
* Add a correlation ID to the headers of requests and responses. Write the ID to the log (Issue #25).
* App Center scripts were added to keep the state of UCR variables, which are set manually inside the docker container (:uv:bug:`54959`).
* The request time is now added to the log file (Issue #28).
* Validation errors are logged as warnings to make filtering the log easier (Issue #895).
* Add HEAD /schools/{school_name} endpoint (Issue #24).
* Allow mapping UDM properties to work groups (:uv:bug:`55259`).
* The ``multipart`` library output is not logged anymore (at ``DEBUG`` level), when retrieving a token (Issue #27).

v1.6.0 (2022-08-24)
-------------------
* Security Issue: An error causing group shares to be created with wrong permissions has been fixed. The permissions of existing shares will be fixed during the joinscript (:uv:bug:`55103`).
* Creating schools with OU names including underscores is now allowed, if the DC name is passed, too (:uv:bug:`55125`).


v1.5.6 (2022-06-30)
-------------------
* Remove create_share from school class objects to avoid conflicts with older Kelvin client versions (:uv:bug:`54916`).

v1.5.5 (2022-06-23)
-------------------
* Add work group resource (:uv:bug:`54876`).
* Allow the creation of school classes without share (:uv:bug:`54875`).
* Entering an invalid school URL does result in HTTP error-code 422 instead of 500 (:uv:bug:`52895`).
* Enable log rotation of the Open Policy Agent (:uv:bug:`54247`).
* The validation was adapted to prevent invalid school names in multi-server environments (:uv:bug:`54793`).
* An error has been fixed, which was raised by invalid UCS\@school roles during the validation (:uv:bug:`54653`).
* Improve date validation error messages (:uv:bug:`54812`).
* Added documentation for the classes resource (:uv:bug:`52734`).
* Updated descriptions of variables in the Swagger UI to fit the expected values and added JSON Examples to descriptions where needed (:uv:bug:`54739`).


v1.5.4 (2022-04-27)
-------------------
* The valid date range is now specified (:uv:bug:`54668`).
* A new App Setting was added to configure the amount CPU cores utilized by the UCS\@school Kelvin REST API (:uv:bug:`54575`).
* It is now possible to define multiple schools for users via PATCH and PUT requests (:uv:bug:`54481`, :uv:bug:`54690`).

v1.5.3 (2022-02-08)
-------------------
* Fixed token requests with authorized user and wrong password leading to ``HTTP 500`` (:uv:bug:`54431`).
* The user get route now uses the correct filter when searching for UDM mapped properties (:uv:bug:`54474`).

v1.5.2 (2022-01-07)
-------------------
* The Kelvin API can now be installed on servers with the role DC Primary and DC Backup (:uv:bug:`54310`).

v1.5.1 (2021-11-30)
-------------------
* The Open Policy Agent component was added to components documentation (:uv:bug:`53960`).
* The log output of the Open Policy Agent is now written to ``/var/log/univention/ucsschool-kelvin-rest-api/opa.log`` (:uv:bug:`53961`).
* The test suite for the ``ucsschool.lib`` component was improved (:uv:bug:`53962`).
* Username generation counter can now be raised above 100 (:uv:bug:`53987`).
* The ``no_proxy`` environment variable is now honored by the Kelvin REST API when accessing the UDM REST API (:uv:bug:`54066`).
* The user resource now has an ``expiration_date`` attribute, which can be used to set the account expiration date. A user won't be able to login from that date on (:uv:bug:`54126`).

v1.5.0 (2021-09-10)
-------------------
* Unix homes are now set correctly for users. (:uv:bug:`52926`)
* The Kelvin API now supports udm properties on all Kelvin resources except roles. (:uv:bug:`53744`)

v1.4.4 (2021-06-29)
-------------------
* The Kelvin API now supports UDM REST APIs using certificates, which are not signed by the UCS-CA. (:uv:bug:`52766`)
* The UCS\@school object validation now validate groups, schools and roles case-insensitive. (:uv:bug:`53044`)

v1.4.3 (2021-06-16)
-------------------
* A security error was fixed, that allowed the unrestricted use of the Kelvin API with unsigned authentication tokens.
  Please update as fast as possible (:uv:bug:`53454`)!

v1.4.2 (2021-05-26)
-------------------
* Support for hooks for objects managed by classes from the package ``ucsschool.lib.models`` was added. See manual section `Python hooks for pre- and post-object-modification actions <https://docs.software-univention.de/ucsschool-kelvin-rest-api/installation-configuration.html#python-hooks-for-pre-and-post-object-modification-actions>`_ for details (:uv:bug:`49557`).
* An error when creating usernames with templates was fixed (:uv:bug:`52925`).

v1.4.1 (2021-05-03)
-------------------
* No error message is logged anymore after the deletion of an object (:uv:bug:`52896`).
* Repeated restarts of the Kelvin server have been fixed.

v1.4.0 (2021-04-20)
-------------------
* The FastAPI framework has been updated to version ``0.63.0``.
* Open Policy Agent was added for access control and implemented partially for the user resource.
* The Kelvin API now supports creating schools.

v1.3.0 (2021-02-18)
-------------------
* It is now possible to change the roles of users. See manual section `Changing a users roles <https://docs.software-univention.de/ucsschool-kelvin-rest-api/resource-users.html#changing-a-users-roles>`_ for details (:uv:bug:`52659`).
* Validation errors when reading malformed user objects from LDAP now produce more helpful error messages (:uv:bug:`52368`).
* UCS\@school user and group objects are now validated before usage, when loading them from LDAP. See manual sections `Resources <https://docs.software-univention.de/ucsschool-kelvin-rest-api/resources.html#resources>`_ and `Backup count of validation logging <https://docs.software-univention.de/ucsschool-kelvin-rest-api/installation-configuration.html#backup-count-of-validation-logging>`_ for details (:uv:bug:`52309`).
* A bug setting the properties ``profilepath`` and ``sambahome`` to empty values when creating users has been fixed (:uv:bug:`52668`).

v1.2.0 (2020-11-12)
-------------------
* Improve user resource search speed: find all matching users with one lookup (:uv:bug:`51813`).
* Add fallback for retrieving LDAP connection settings from UCR if environment variables are not available (:uv:bug:`51154`).
* Add attribute ``kelvin_password_hashes`` to user resource. It allows overwriting the password hashes in the UCS LDAP with the ones delivered. Use only if you know what you're doing!

v1.1.2 (2020-08-11)
-------------------
* The OpenAPI schema of the UDM REST API has been restricted to authenticated users. The Kelvin API now uses the updated ``update_openapi_script``, passing credentials to update the OpenAPI client library (:uv:bug:`51072`).
* The school class resource has been modified to accept class name containing only one character (:uv:bug:`51363`).
* Setting and changing the ``password`` attribute has been fixed (:uv:bug:`51285`).
* The UCS CA is now registered in the HTTP client certification verification backend to prevent SSL certification errors when communicating with the UDM REST API on the Docker host (:uv:bug:`51510`).
* The ``school_admin`` role is now supported (:uv:bug:`51509`).
* Update Docker image base to Alpine 3.12, updating Python to 3.8 (:uv:bug:`51768`).

v1.1.1 (2020-06-15)
-------------------
* The validation of the ``name`` attribute of the ``SchoolClass`` resource has been fixed to allow short class names like ``1``.
* The ``password`` attribute of the ``User`` resource has been fixed.
* The signatures of the ``UserPyHook`` methods have been adapted to be able to await asynchronous methods.
* The UCS CA is now added to the ``certifi`` SSL certification store.
* Support for the ``school_admin`` role was added.


v1.1.0 (2020-04-15)
-------------------
* The UDM REST API Python Client library has been updated to version ``0.4.0``, so it can handle authorized access to the UDM REST API OpenAPI schema.

v1.0.1 (2020-02-17)
-------------------
* The ucsschool lib has been extended to allow for context types other than ``school`` in ``ucsschool_roles`` attribute of most resources.

v1.0.0 (2020-01-20)
-------------------
* Initial release.
