.. SPDX-FileCopyrightText: 2021-2023 Univention GmbH
..
.. SPDX-License-Identifier: AGPL-3.0-only

Overview
========

The *UCS\@school Kelvin REST API* provides HTTP endpoints to create and manage UCS\@school domain objects like school users, school classes, schools (OUs) and computer rooms.

The same objects can be managed through a graphical web interface (UMC modules) and a Python API.

The components participating in the *UCS\@school Kelvin REST API* are:

* clients of the *UCS\@school Kelvin REST API* (for example the `Python client`_)
* the *UCS\@school Kelvin REST API* server on the DC master / DC backup [#dcmasterbackup]_
* the `Open Policy Agent`_ used for authorization
* the `UDM REST API client`_ component of the *UCS\@school Kelvin REST API*
* the :ref:`UDM REST API server <udm-rest-api>` on the DC master
* the LDAP server on the DC master

Components
----------

To be more precise, let's take a look at the topology picture, starting with the client:

.. image:: components.png
   :alt: Interaction of components.

#. Clients are HTTP clients sending requests to ``https://<fqdn>/ucsschool/kelvin/v1/<resource>/`` or ``https://<fqdn>/ucsschool/kelvin/v2/<resource>/`` with ``<fqdn>`` being the address of the DC master and ``<resource>`` being the object type (users, classes etc) to manage. The ``v2`` endpoints use the same protocol as ``v1``. When reading or searching for objects, however, ``v2`` does not support hooks.
#. The *UCS\@school Kelvin REST API* can only be accessed through HTTPS on the DC master or DC backup after installing an app (see installation and configuration instructions). The web server `Apache <https://httpd.apache.org/>`_ runs a reverse proxy for the URL path ``/ucsschool/kelvin/``. All access to that path is forwarded to the *UCS\@school Kelvin REST API* server running *inside a Docker container*.
#. To manage the UCS\@school resources, a token must first be retrieved at ``https://<fqdn>/ucsschool/kelvin/token/``. The server will access the OpenLDAP server directly to authenticate and authorize the connecting client. If both succeed, a temporary token is issued to the client.
#. When the client requests a resource (including a valid token in the transmission), the *UCS\@school Kelvin REST API* server will use its *UDM REST API client* component to access the UDM REST API on the DC master.
#. The UDM REST API will then query the OpenLDAP server to retrieve the required information or make the requested changes.

.. _overview-v2-architecture:

Version 2 architecture
----------------------

.. versionadded:: 4.0.0

.. important::

   The version 2 API is a **preview and not intended for production use**.
   Version 1 remains the stable, maintained, and recommended API for production.

The version 1 API described above reads every request live from LDAP through the UDM REST
API. The **version 2** API works differently: read and search requests (``GET``, ``HEAD``)
are served from a PostgreSQL-backed cache instead of querying LDAP directly. This improves
performance for read-heavy workloads, at the cost of new infrastructure and eventual
consistency for changes made outside the version 2 API.
Write requests (``POST``, ``PUT``, ``PATCH``, ``DELETE``) still go through the
UDM REST API just like in version 1. Their result is then stored in the cache as well.

Two additional components participate in the version 2 API:

* the Kelvin DB, a **PostgreSQL** database, which stores schools, groups, and users (see
  :ref:`configuration-database`)
* the **Kelvin connector**, which subscribes to the `Provisioning Service
  <https://docs.software-univention.de/nubus-kubernetes-architecture/latest/en/components/provisioning-service.html>`_
  and mirrors changes into that database (see
  :ref:`configuration-provisioning-subscription`)

.. note::

   The Kelvin connector runs **only on the Primary Directory Node**.
   Consequently, for the version 2 API to work on a Backup Directory Node, Kelvin must
   also be installed on the Primary Directory Node.

.. _overview-v2-consistency:

**Read your own writes:** a write request to the version 2 API stores its result in the Kelvin DB before it answers.
A client that reads an object right after writing it gets the state it has written.
This includes the classes and workgroups that a user joined or left with the request.
Each write request takes a bit longer than in version 1,
because the Kelvin REST API reads the object from UDM again and stores it.

**Eventual consistency:** all other changes reach the Kelvin DB through the Kelvin connector.
It can take a moment, usually 1 to 2 seconds, until the version 2 API returns them.
This applies to:

* changes made outside the version 2 API,
  for example with the version 1 API, in the UMC, with an import, or with UDM
* changes that UDM hooks make to other objects during a write request
* the educational and administrative servers of a school that was just created
* the result of a write request that the Kelvin REST API couldn't store in the Kelvin DB.
  The request still succeeds, because the change is saved in LDAP,
  and the Kelvin REST API logs a warning.

.. versionchanged:: 6.0.0

   The version 2 API returns the result of its own write requests right away.

.. _`Python client`: https://kelvin-rest-api-client.readthedocs.io/en/latest/
.. _`Open Policy Agent`: https://www.openpolicyagent.org/
.. _`UDM REST API client`: https://udm-rest-client.readthedocs.io/en/latest/


.. rubric:: Footnotes

.. [#dcmasterbackup] The app *UCS\@school Kelvin REST API* can be installed on both DC master and DC backup. The rest of the text will talk only about *DC master*, but the same is valid for *DC backup*.
