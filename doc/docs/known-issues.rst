.. SPDX-FileCopyrightText: 2021-2023 Univention GmbH
..
.. SPDX-License-Identifier: AGPL-3.0-only

Known Issues
============

Rebuilding the UDM REST API Client
----------------------------------
The *UCS\@school Kelvin REST API* server connects to the :ref:`UDM REST API <udm-rest-api>` in :cite:t:`uv-developer-reference` server to execute modifications of the LDAP database.
So the *UCS\@school Kelvin REST API* server is itself a *client* of the UDM REST API.
The `Python UDM REST API Client`_ library is used for communication with the UDM REST API.

The UDM REST API does also provide an OpenAPI schema.
A part of the Python UDM REST API Client library is auto-generated from it using the *OpenAPI Generator* mentioned above.

.. warning::
    Whenever a new UDM module, extended option or extended attribute is installed, the *OpenAPI client* library used by the Python UDM REST API Client library **must** be rebuild to be able to access the new module/attribute.

Although the *OpenAPI client* library rebuild is automatically triggered, because of :uv:bug:`50253` the UDM REST API server will not have been reloaded.
This will prevent the changes to be incorporated into the UDM REST client of the UCS\@school Kelvin REST API server.

**It is thus necessary to rebuild the OpenAPI client manually.**

This can be done with the following commands:

.. code-block:: console

    $ systemctl restart univention-directory-manager-rest.service
    $ univention-app shell ucsschool-kelvin-rest-api /var/lib/univention-appcenter/apps/ucsschool-kelvin-rest-api/data/update_openapi_client
    $ univention-app restart ucsschool-kelvin-rest-api


No pagination
-------------
Pagination of resource collections has not yet been implemented.
When it is, there will be `Python UDM REST API Client`_ entries in the response ``headers``.
The format of the JSON response in the *body will not change*.

.. _Python UDM REST API Client: https://github.com/univention/python-udm-rest-api-client


Where ``v2`` reads can be slower than ``v1``
--------------------------------------------
The ``v2`` read and search endpoints (``GET``, ``HEAD``) answer from a local, pre-replicated
database instead of querying the :ref:`UDM REST API <udm-rest-api>` and LDAP directly.
For most resources (listing or fetching users, classes, workgroups, and schools) this is
considerably faster than ``v1``.

There are, however, a few endpoints where ``v2`` is *slower* than ``v1``:

* listing roles (``GET /roles/``) and retrieving a single role (``GET /roles/{name}``), and
* checking a school for existence (``HEAD /schools/{name}``).

In typical situations, the absolute response times for these endpoints remain small,
and the difference is only noticeable in direct ``v1``-versus-``v2`` comparisons.


``/v2/users/`` endpoint does not return any Exam users
------------------------------------------------------
Unlike the v1 endpoint, the ``/v2/users/`` endpoint does not return any Exam users.


``/v2/users/`` searches by ``ucsschool_roles`` only match roles of schools
--------------------------------------------------------------------------
Unlike the v1 endpoint, the ``ucsschool_roles`` parameter of the ``/v2/users/`` endpoint
only matches entries with the context type ``school``, for example ``teacher:school:DEMOSCHOOL``.
Entries with other context types aren't stored for the version 2 API,
so a search for them, for example ``teacher:exam:DEMOSCHOOL``, is rejected with the status code ``422``.
Use the v1 endpoint for these searches.
Users stored before version 5.0.0 keep them as entries with the context type ``school`` until their next change,
so a search for ``myrole:school:DEMOSCHOOL`` also finds users that only have ``myrole:mycontext:DEMOSCHOOL``.
The ``roles`` parameter matches the roles of these entries as well,
for example ``staff`` for ``staff:mycontext:DEMOSCHOOL``.
To correct all users at once, synchronize all objects again as described in :ref:`configuration-provisioning-resync`.


``/v2/users/`` searches by ``roles`` read the ``ucsschool_roles`` entries
-------------------------------------------------------------------------
Unlike the v1 endpoint,
the ``roles`` parameter of the ``/v2/users/`` endpoint reads the roles
from the user's ``ucsschool_roles`` entries with the context type ``school``
instead of the LDAP object classes.
Users whose roles and object classes contradict each other
can therefore appear in different results of the two endpoints,
see :ref:`searching by role <users-search-roles>`.


``v2`` can keep returning an object that was deleted right after its creation
-----------------------------------------------------------------------------
If an object is created with the version 2 API
and deleted outside of the Kelvin REST API within moments, for example in the UMC or with UDM,
the version 2 API can keep returning it.
This happens only if the object is deleted before the UCS domain has processed its creation,
because the Kelvin connector then isn't notified about the object at all.
Objects deleted with the version 2 API aren't affected.

To remove such objects, empty the version 2 database and synchronize all objects again
as described in :ref:`configuration-provisioning-empty-database`.


Kelvin connector log level cannot be adjusted
---------------------------------------------
The log level of the Kelvin connector, which keeps the version 2 database in sync, cannot
be adjusted yet.


No indicator for the initial synchronization
--------------------------------------------
After installing or upgrading to Kelvin 4.0.0, the Kelvin connector performs an initial
synchronization of all existing schools, groups, and users into the database that backs the
version 2 API (see :ref:`upgrade-to-4`). There is no dedicated way yet to check
whether this initial synchronization has finished.

As a workaround, either:

* create a new user and wait until it appears in the version 2 API. Because the
  synchronization is ordered, all previously existing objects are present once the new user
  shows up; or
* watch the connector logs and wait until log activity subsides:

  .. code-block:: console

      $ docker logs ucsschool-kelvin-rest-api_provisioning_1
