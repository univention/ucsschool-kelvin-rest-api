.. SPDX-FileCopyrightText: 2021-2023 Univention GmbH
..
.. SPDX-License-Identifier: AGPL-3.0-only

.. _install-and-config:

Installation and configuration
==============================

Installation
------------

The app *UCS\@school Kelvin REST API* must be installed on the DC master or DC backup.
This can be done either through the UMC module *Univention App Center* or on the command line:

.. code-block:: console

    $ univention-app install ucsschool-kelvin-rest-api

Prerequisites
^^^^^^^^^^^^^

.. versionadded:: 4.0.0

   With Kelvin 4.0.0, the version 2 API introduces two new infrastructure dependencies.

* **PostgreSQL** is pulled in automatically as an app dependency. No manual action is
  required; see :ref:`configuration-database` for the database that is created.
* The `Provisioning Service
  <https://docs.software-univention.de/nubus-kubernetes-architecture/latest/en/components/provisioning-service.html>`_
  app must be present in the domain (version minimum: 2.2). It backs the synchronization that keeps the version 2
  API's Kelvin DB up to date. The Provisioning Service is **not** installed automatically.
  Install it before installing or upgrading Kelvin, for example, on the Primary Directory
  Node:

  .. code-block:: console

      $ univention-app install provisioning-service


.. _upgrade-to-4:

Upgrade to Kelvin 4.0.0
^^^^^^^^^^^^^^^^^^^^^^^

Kelvin 4.0.0 introduces the version 2 API as a **preview**. Version 1 is unaffected by
the upgrade and continues to work as before.

Before upgrading, make sure the Provisioning Service is installed in the domain (see
:ref:`Prerequisites <prerequisites>`). If it is missing, the upgrade aborts early before
any changes are made.

After the upgrade, the :ref:`Kelvin connector <overview-v2-architecture>` performs an
**initial synchronization** of all existing schools, groups, and users into the PostgreSQL
database that backs the version 2 API. This runs in the background and can take a while,
especially in large environments. The version 2 API only returns complete results once
this initial synchronization has finished.

.. note::

   There is no dedicated way yet to check whether the initial synchronization has
   finished; see :doc:`known-issues` for a workaround.

The join script :file:`50ucsschool-kelvin-rest-api.inst` should run automatically.
To verify if it succeeded, open the *Domain join* UMC module or run:

.. code-block:: console

    $ univention-check-join-status

If it hasn't run, start it in the UMC module or execute:

.. code-block:: console

    $ univention-run-join-scripts

If problems occur during installation or join script execution, relevant log files are:

#. :file:`/var/log/univention/appcenter.log`
#. :file:`/var/log/univention/join.log`

.. _upgrade-to-6:

Upgrade to Kelvin 6.0.0
^^^^^^^^^^^^^^^^^^^^^^^

From version 6.0.0 on, the *UCS\@school Kelvin REST API* takes the UCR variables it uses from the host,
see :ref:`configuration-host-ucr`.
Earlier versions kept a copy of these variables in the Docker container,
and earlier versions of this manual said to change some of them there,
for example ``ucsschool/username/max_length``.
The first start after the upgrade overwrites the values in the container with the values of the host.

So that no value is lost unnoticed, an upgrade from a version before 6.0.0 checks the UCR variables of the container first.
The upgrade aborts before it changes anything,
if the container sets one of the synchronized variables with ``ucr set`` to a value that differs from the host,
or that the host doesn't set.
The terminal and the *App Center* UMC module then list these variables:

.. code-block:: text

   The upgrade would overwrite these UCR variables in the container of the application 'UCS@school Kelvin REST API' with the values of the host:
   ucsschool/ldap/default/groupprefix/pupils: 'pupils-' -> 'schueler-'
   ucsschool/username/max_length: '15' -> (unset)
   See https://docs.software-univention.de/ucsschool-kelvin-rest-api/installation-configuration.html#upgrade-to-6

Each line names a variable, its value in the container, and the value of the host that would replace it.
``(unset)`` means that the host doesn't set the variable,
so the upgrade removes it from the container, and the *UCS\@school Kelvin REST API* uses its default.

The check doesn't list:

* empty values, which earlier versions created in the container for variables that the host doesn't set.
  The exception is ``ucsschool/validation/username/windows-check``:
  an empty value turns the check for Windows reserved names off, and an unset one turns it on.
  To keep the check off, set the variable to ``no`` on the host or force it in the container, as described below.
* values set in the container with ``ucr set --force``, which keep taking effect after the upgrade
* variables that the host sets, but the container doesn't.
  They take effect after the upgrade as well, see the :doc:`changelog`.

Decide for each listed variable which value the *UCS\@school Kelvin REST API* should use,
and follow the matching scenario below.
Then start the upgrade again.
The upgrade only continues if no variable is listed any more,
or if you accept that it overwrites the remaining ones.

.. _upgrade-to-6-host-value:

The value of the host is the right one
""""""""""""""""""""""""""""""""""""""

The value in the container is outdated, for example because it was copied from the host at the installation
and the host value changed later, or it isn't needed any more.
Let the upgrade overwrite it.
After you have handled all other listed variables,
set the UCR variable ``ucsschool/kelvin/accept-host-ucr-sync`` to ``yes`` on the host and start the upgrade again:

.. code-block:: console

   $ ucr set ucsschool/kelvin/accept-host-ucr-sync=yes
   $ univention-app upgrade ucsschool-kelvin-rest-api

The variable only affects upgrades from versions before 6.0.0.
You can remove it after the upgrade:

.. code-block:: console

   $ ucr unset ucsschool/kelvin/accept-host-ucr-sync

.. _upgrade-to-6-container-value-everywhere:

The value of the container is the right one for the host as well
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""

The host should use the value too,
for example because the value was only ever set in the container by mistake,
or the UCS\@school import and the UCS\@school UMC modules on the host should behave like the *UCS\@school Kelvin REST API*.
Set the value on the host:

.. code-block:: console

   $ ucr set ucsschool/username/max_length=15

The variable then isn't listed any more,
and later changes on the host take effect in the *UCS\@school Kelvin REST API* after a restart of the app.

.. _upgrade-to-6-container-value-only:

The value of the container is only right for the *UCS\@school Kelvin REST API*
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""

The *UCS\@school Kelvin REST API* has to use a value that differs from the host,
and the host has to keep its own value.
Force the value in the container:

.. code-block:: console

   $ univention-app shell ucsschool-kelvin-rest-api ucr set --force ucsschool/username/max_length=15

The variable then isn't listed any more.
The forced value persists across restarts, reinitializations, and upgrades of the app,
and the container log warns on every start that it shadows the value of the host,
see :ref:`configuration-host-ucr`.

.. _upgrade-to-6-own-sync:

The values were copied from the host by your own script
"""""""""""""""""""""""""""""""""""""""""""""""""""""""

You copy UCR variables from the host into the container yourself,
for example with a cron job, a hook, or after each upgrade.
From version 6.0.0 on, the *UCS\@school Kelvin REST API* does this on every start of the container,
so a variable listed here is one whose copy is outdated,
or one that your script sets to a value of its own.
Decide for each of them with the scenarios above.
After the upgrade, remove your script:
a value that it writes into the container with ``ucr set`` is overwritten at the next start of the container.

.. _upgrade-to-6-unreadable:

The check can't read the UCR variables of the container
"""""""""""""""""""""""""""""""""""""""""""""""""""""""

If the check can't read the UCR files of the container, the upgrade aborts as well.
Compare the synchronized variables in the container with the host yourself:

.. code-block:: console

   $ PATTERN='^((ucsschool/(import|ldap|validation)|groups/default|users/default)/[^:]*|dhcpd/ldap/base|ldap/server/(name|port)|mail/hosteddomains|ucsschool/(default/share/nfs|local/oulist|singlemaster|username/max_length)): '
   $ univention-app shell ucsschool-kelvin-rest-api ucr dump | grep -E "$PATTERN" > container.txt
   $ ucr dump | grep -E "$PATTERN" > host.txt
   $ diff container.txt host.txt

Handle each difference with the scenarios above,
then set ``ucsschool/kelvin/accept-host-ucr-sync`` to ``yes`` on the host to upgrade without the check,
as described in :ref:`upgrade-to-6-host-value`.

Configuration
-------------

The *UCS\@school Kelvin REST API* can be used out of the box, but there are various parameters that can be configured.

.. hint::

   The command ``univention-app configure --list ucsschool-kelvin-rest-api``
   lists all available app settings and their current values.

.. hint::

   App Settings can be changed using the command line with ``univention-app
   configure ucsschool-kelvin-rest-api --set ucsschool/kelvin/log_level=DEBUG &&
   univention-app restart ucsschool-kelvin-rest-api``

.. _configuration-host-ucr:

UCR variables of the host
^^^^^^^^^^^^^^^^^^^^^^^^^

.. versionadded:: 6.0.0

The *UCS\@school Kelvin REST API* uses UCR variables of the UCS host,
for example ``ucsschool/username/max_length`` or ``ucsschool/ldap/default/groupprefix/pupils``.
Every time the *UCS\@school Kelvin REST API* container starts,
it synchronizes these variables from the host into the container.
The synchronization writes the values of the host into the UCR layer of the container that ``ucr set`` writes to:
a value set inside the container with ``ucr set`` is overwritten, and a variable that isn't set on the host is unset in the container.
Only a forced value, as described below, takes precedence.
For the upgrade from a version before 6.0.0, see :ref:`upgrade-to-6`.

The synchronization covers the following UCR variables:

* all variables below ``ucsschool/import/``, ``ucsschool/ldap/``, ``ucsschool/validation/``,
  ``groups/default/``, and ``users/default/``
* ``dhcpd/ldap/base``, ``ldap/server/name``, ``ldap/server/port``, ``mail/hosteddomains``, ``ucsschool/default/share/nfs``, ``ucsschool/local/oulist``,
  ``ucsschool/singlemaster``, and ``ucsschool/username/max_length``

The app settings ``ucsschool/kelvin/*`` and the variables the App Center sets for the container,
like ``ldap/hostdn`` or ``server/role``, aren't synchronized.
The exception are ``ldap/server/name`` and ``ldap/server/port``:
the App Center sets them when it creates the container,
but the restore of an older container after an upgrade or a reinitialization would bring back outdated values.

A change of such a variable on the host takes effect after a restart of the app:

.. code-block:: console

   $ ucr set ucsschool/username/max_length=25
   $ univention-app restart ucsschool-kelvin-rest-api

A change of a variable below ``ucsschool/ldap/default/container/`` or ``ucsschool/ldap/default/groupprefix/``
doesn't rename existing containers and groups.
After the restart, the *UCS\@school Kelvin REST API*, like the UCS\@school tools on the host,
no longer finds the objects of the schools that already exist.
Don't change these variables once schools exist.

To list the synchronized variables, run:

.. code-block:: console

   $ univention-app shell ucsschool-kelvin-rest-api kelvin-sync-host-ucr --list

Only if the container really needs a value that differs from the host,
set it inside the container with ``ucr set --force`` and restart the app.
The forced value takes precedence over the synchronized one
and persists across restarts, reinitializations, and upgrades of the app.
The synchronization still writes the host value below it,
and the container log warns on every start that the value is shadowed.
To use the host value again, remove the forced value and restart the app:

.. code-block:: console

   $ univention-app shell ucsschool-kelvin-rest-api ucr set --force ucsschool/username/max_length=15
   $ univention-app restart ucsschool-kelvin-rest-api

   $ univention-app shell ucsschool-kelvin-rest-api ucr unset --force ucsschool/username/max_length
   $ univention-app restart ucsschool-kelvin-rest-api

On a single server, creating a school with the *UCS\@school Kelvin REST API* doesn't set ``dhcpd/ldap/base``.
If the host doesn't set it, the DHCP server object of the host isn't moved into the DHCP service of the new school.
Create the first school of a single server on the host instead.

The synchronization reads the files :file:`/etc/univention/base*.conf` of the host,
which are mounted read-only into the container below :file:`/host-ucr`.
The container log shows the synchronized changes:

.. code-block:: console

   $ journalctl CONTAINER_NAME=ucsschool-kelvin-rest-api_api_1

After a reinitialization or an upgrade of the app,
the synchronization runs again when the App Center restores the data of the previous container.
The messages of this run are in :file:`/var/log/univention/appcenter.log`.

If one of these files is missing on the host when Docker creates the container,
Docker creates a directory in its place.
The container then doesn't start, and its log names the file.
The directory also makes the ``ucr`` command on the host fail.
To recover, remove the directory, recreate the file, and reinitialize the app,
for example for :file:`base-forced.conf`:

.. code-block:: console

   $ rmdir /etc/univention/base-forced.conf
   $ ucr dump > /dev/null
   $ univention-app reinitialize ucsschool-kelvin-rest-api

A restart of the app isn't enough,
because it reuses the container, which still holds a directory in place of the file.


Number of cores
^^^^^^^^^^^^^^^

The number of CPU cores used by the *UCS\@school Kelvin REST API* app can be configured.
The default is ``2``. Values below ``1`` start one process for each available CPU.
The value can be changed through the *app settings* of the *UCS\@school Kelvin REST API* app in the *Univention App Center* UMC module.

.. _configuration-token-validity:

Token validity
^^^^^^^^^^^^^^

All HTTP requests to resources must carry a valid JWT token. The number of minutes a token is valid can be configured. The default is ``60``. The value can be changed through the *app settings* of the *UCS\@school Kelvin REST API* app in the *Univention App Center* UMC module.

Custom CA Certificates
^^^^^^^^^^^^^^^^^^^^^^^

By default, the *UCS\@school Kelvin REST API* only connects to an LDAP server which is using the CA provided by UCS.
If the LDAP server uses a different CA, that CA needs to be configured on the UCS host system.
The app is using the CA trust store from the UCS host system. The app is restarting if the certificates are updated by ``update-ca-certificates``, you can disable the automatic restart in the Univention App Center settings.


Log level
^^^^^^^^^

The minimum severity for log messages written to :file:`/var/log/univention/ucsschool-kelvin-rest-api/http.log` can be configured. The default is ``INFO``. The value can be changed through the *app settings* of the *UCS\@school Kelvin REST API* app in the *Univention App Center* UMC module.

Validation logging
^^^^^^^^^^^^^^^^^^

.. versionchanged:: 6.0.0

   An empty value turns the logging off. The variable is synchronized from the host.

The UCR variable ``ucsschool/validation/logging/enabled`` turns the validation logging on or off.
The logging is on if the variable isn't set or has a true value, such as ``yes``.
Any other value, including an empty one, turns it off.
Set it on the host and restart the app, see :ref:`configuration-host-ucr`.

Backup count of validation logging
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. versionchanged:: 6.0.0

   The variable is synchronized from the host, and a value set inside the container with ``ucr set`` is overwritten at the next start.

The UCR variable ``ucsschool/validation/logging/backupcount`` sets the amount of copies of the log file ``ucs-school-validation.log``, which should be kept in rotation. The default is ``60``.
Set it on the host and restart the app, see :ref:`configuration-host-ucr`.

Configuration of user object management (import configuration)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The directory :file:`/var/lib/ucs-school-import/configs` is mounted as a *volume* into the Docker container where the *UCS\@school Kelvin REST API* runs. This makes it accessible from the host as well as from inside the container.

The directory contains the file ``kelvin.json``, which is the top level configuration file for the UCS\@school import code, executed when ``user`` objects are managed.
Documentation for the UCS\@school import configuration is available only in German in :cite:t:`uv-ucsschool-import`.

.. _configuration-udm-properties:

UDM Properties
^^^^^^^^^^^^^^

Previous versions of Kelvin already had ``udm_properties`` functionality available for user resources.
With the release of Kelvin 1.5.0, the ``udm_properties`` functionality is also supported for all other resources
(except roles) as well. The list of ``mapped_udm_properties`` can be configured in
:file:`/etc/ucsschool/kelvin/mapped_udm_properties.json`.

The format of the ``mapped_udm_properties.json`` is::

    {
        "name_of_resource": ["name_of_property_to_map",...],
        ...
    }

For example:

.. code-block:: json

    {
        "user": ["unixhome", "title"],
        "school_class": ["mailAddress"],
        "school": ["description"]
    }

The following restrictions have to be observed:

#. The Kelvin configuration may also contain a ``mapped_udm_properties``. This refers to the user resource.
   If there is also a configuration for the key ``user`` in ``mapped_udm_properties.json``, it will override the
   ``mapped_udm_propertes`` Kelvin configuration (for users only).
#. Any udm property that is directly linked to an already existing model field results in an invalid configuration.
   It is not allowed, for example, to configure the ``description`` of a school class as an udm property, since it is
   already present in the model itself. This is now also true for the user resource, where this was possible before.

.. important::

   Please be advised that this direct access to udm properties is in no way
   checked or validated by any UCS\@school logic and thus can lead to corrupt
   objects and errors on your system, if not used correctly.

Python hooks for user object management (import hooks)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

*Read next chapter about hooks for non-user objects like school classes.*

.. note::

   Hooks are only triggered by **v1** endpoints and by **v2 write** endpoints
   (``POST``, ``PUT``, ``PATCH``, ``DELETE``).
   The **v2 read and search** endpoints (``GET``) query the Kelvin database directly,
   bypassing the UCS\@school import layer, and therefore **do not execute hooks**.

The directory :file:`/var/lib/ucs-school-import/kelvin-hooks` is mounted as a *volume* into the Docker container, so it can be accessed from the host. The directory content is scanned when the Kelvin API server starts.
If it contains classes that inherit from ``ucsschool.importer.utils.import_pyhook.ImportPyHook``, they are executed when users are managed through the Kelvin API.
The hooks are very similar to the Python hooks for the UCS\@school import (see :cite:t:`uv-ucsschool-import`).
The differences are:

* Python 3.7 only
* Only three types of hooks are executed: ``UserPyHook``, ``FormatPyHook`` and ``ConfigPyHook`` (all located in modules in the ``ucsschool.importer.utils`` package).
* ``self.dry_run`` is always ``False``
* ``self.lo`` is always a LDAP connection with write permissions (``cn=admin``) as ``dry_run`` is always ``False``
* ``FormatPyHook`` and ``ConfigPyHook`` are the same as in the UCS\@school import, but a ``UserPyHook`` hook instance has an additional member ``self.udm``.

``self.udm`` is an instance of ``udm_rest_client.udm.UDM`` (see `Python UDM REST Client`_).
It can be used to comfortably query the UDM REST API running on the DC master.
When using the UCS\@school lib or import, it must be used in most places that ``self.lo`` was used before.

**Important**: When calling methods of *ucsschool* objects (e.g. ``ImportUser``, ``SchoolClass`` etc.) ``self.udm`` must be used instead of ``self.lo`` and those methods may have to be used with ``await``. Thus hooks methods will be ``async``.
For example:

.. code-block:: python

    async def post_create(self, user: ImportUser) -> None:
        user.firstname = "Sam"
        awaituser.modify(self.udm)

        udm_user_obj = await user.get_udm_object(self.udm)
        udm_user_obj["foo"] = "bar"
        await udm_user_obj.save()  # UDM REST Client object: "save", not "modify"


Python hooks for pre- and post-object-modification actions
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

*Read previous chapter about hooks for user objects.*

Since version ``1.4.2`` of the *UCS\@school Kelvin REST API* app it is possible to execute custom Python code before and after the creation, modification, moving or deletion of any UCS\@school object.

To use the hook functionality a Python class deriving from ``ucsschool.lib.models.hook.Hook`` (`https://github.com/.../hook.py <https://github.com/univention/ucs-school/blob/feature/kelvin/ucs-school-lib/modules/ucsschool/lib/models/hook.py>`_) must be created.

In the class methods ``pre_create()``, ``post_create()``, ``pre_modify()`` and so on can be implemented. They will be executed at the specified time.

The Python module with the hook class must be stored in the directory ``/var/lib/ucs-school-lib/kelvin-hooks``. Please note that it is a different directory than the one from the previous chapter.

Two examples can be found at `https://github.com/.../hook_example1.py
<https://github.com/univention/ucs-school/blob/feature/kelvin/ucs-school-lib/usr/share/doc/python-ucs-school/hook_example1.py>`_ and `https://github.com/.../hook_example2.py
<https://github.com/univention/ucs-school/blob/feature/kelvin/ucs-school-lib/usr/share/doc/python-ucs-school/hook_example2.py>`_.

The API for those hooks is almost identical to the one described in `Python hooks for user object management (import hooks)`_.
The main differences are that the attribute ``self.dry_run`` does not exist, a UCR instance is available in ``self.ucr`` and the class attribute ``model``.

The class attribute ``model`` is used to determine for objects of which classes (models) the hook should be executed.
The hook will also be executed for subclasses of the one defined here.
If for example ``model = Teacher`` (from module ``ucsschool.lib.models.user``), the hooks methods would also be execute for objects of ``TeachersAndStaff``, but not for those of type ``Staff`` or ``Student`` (as they are not derived from ``Teacher``).

The class attribute ``priority`` defines the order in which methods of hooks for the same type (same ``model``) are executed, or if they are deactivated.
Methods with higher numbers are executed before those with lower numbers.
If the value is ``None`` the method will not run.

The methods ``pre_create()``, ``post_modify()`` and so on receive the object being modified and return ``None``.
The type of ``obj`` is the one in ``model`` (or a subclass).

To add custom initialization code, ``__init__()`` can be implemented the following way:

.. code-block:: python

    from ucsschool.lib.models.hook import Hook
    # from udm_rest_client import UDM
    # from univention.admin.uldap import LoType

    class MailForSchoolClass(Hook):
        def __init__(self, udm: UDM, lo: LoType = None, *args, **kwargs) -> None:
            super(MailForSchoolClass, self).__init__(udm, lo, *args, **kwargs)
            # From here on self.lo, self.logger and self.ucr are available.
            # You code here.

To activate a hook, or a change to a hook, restart the *UCS\@school Kelvin REST API* Docker container:

.. code-block:: console

    $ univention-app restart ucsschool-kelvin-rest-api


Further reading about the UCS\@school hooks is available for German readers in :ref:`pyhooks` in :cite:t:`uv-ucsschool-manual`.
Please note that the example in that text is for the synchronous variant, missing the ``async/await`` keywords and not using the UDM REST API client. Compare with the examples linked in this chapter.

.. _configuration-database:

Database settings
^^^^^^^^^^^^^^^^^

.. versionadded:: 4.0.0

   With Kelvin 4.0.0, the Kelvin REST API requires a PostgreSQL database.


When you install Kelvin on a Primary Directory Node or Backup Directory Node, a PostgreSQL database named
``ucsschool-kelvin-rest-api`` is created by the App Center.
The Kelvin app uses this database unless otherwise configured.

There are three app settings that control the database connection: ``ucsschool/kelvin/db/uri``,
``ucsschool/kelvin/db/username``, and ``ucsschool/kelvin/db/password``. The URI must be of the form
:samp:`postgresql://{host}:{port}/{database}?{options}`, for example ``postgresql://primary.school.test:5432/kelvin?sslmode=require``.

.. important::

   Changing any of these three settings, for example when rotating the database password,
   only takes effect after restarting the app.
   The *UCS\@school Kelvin REST API* container and the Kelvin connector each read the database
   credentials once at startup and keep using them for as long as the process runs,
   so a change to the files or app settings on disk has no effect on an already running container.
   Restart the app after changing ``ucsschool/kelvin/db/uri``, ``ucsschool/kelvin/db/username``,
   or ``ucsschool/kelvin/db/password``:

   .. code-block:: console

       $ univention-app restart ucsschool-kelvin-rest-api

   On multi-node installations, do this on every node that has the app installed.

When you install Kelvin on multiple nodes,
all other Kelvin apps use the database that the first app installation creates.

When you have existing Kelvin installations and want to use a different database,
you need to change the Kelvin app settings on all nodes manually,
then restart the app on each of those nodes as described above.

.. code-block:: console
   :caption: Changing the database URL from the command line

   univention-app configure ucsschool-kelvin-rest-api --set ucsschool/kelvin/db/uri="postgresql://backup1.school.test:5432/kelvin?sslmode=require"
   univention-app restart ucsschool-kelvin-rest-api

The database schema that Kelvin supplies can change during app upgrades.
Kelvin checks the database revision at runtime and returns an error if it isn't compatible.

.. _configuration-provisioning-subscription:

Provisioning subscription
^^^^^^^^^^^^^^^^^^^^^^^^^^

.. versionadded:: 4.0.0

The :ref:`Kelvin connector <overview-v2-architecture>` keeps the version 2 database in
sync by subscribing to the Provisioning Service. This subscription is set up automatically
during the join and only on the Primary Directory Node. Its configuration is stored in the
file :file:`provisioning/provisioning_config.json` in the app's configuration directory
(:file:`/var/lib/univention-appcenter/apps/ucsschool-kelvin-rest-api/conf/`). Under normal
operation there is nothing to configure here manually.

.. _configuration-provisioning-resync:

Synchronize all objects again
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

If objects are missing from the version 2 API, synchronize all existing schools, groups,
and users into the version 2 database again. To do this, remove the stored versions of the objects
and re-create the subscription.
Run the following commands as ``root`` on the Primary Directory Node:

.. code-block:: console

    $ cd /var/lib/univention-appcenter/apps/ucsschool-kelvin-rest-api/conf/provisioning/
    $ mv provisioning_config.json provisioning_config.json.bak
    $ univention-run-join-scripts --force --run-scripts 50ucsschool-kelvin-rest-api.inst
    $ cd /etc/ucsschool/kelvin/
    $ PGPASSWORD="$(cat postgresql-kelvin.secret)" psql "$(cat postgresql-kelvin.uri)" \
        --username="$(cat postgresql-kelvin.username)" \
        --command='TRUNCATE object_version'
    $ univention-app restart ucsschool-kelvin-rest-api

The Kelvin connector stores the version of each object it synchronizes
and skips changes that aren't newer than the stored version.
The initial synchronization sends each object with its current version,
so without the ``TRUNCATE`` command the Kelvin connector would skip every object that it has synchronized before.
The join script deletes the subscription, creates it again, and requests a new initial
synchronization. The ``TRUNCATE`` command runs after it, so that the Kelvin connector
can't store versions from the deleted subscription anymore. These could bring back an object deleted in the meantime.
The restart makes the Kelvin connector use the new subscription. It updates the objects that already exist in the
database and stores their versions again.
The file :file:`provisioning_config.json.bak` holds the credentials of the deleted
subscription and is no longer needed. You can delete it.

The synchronization runs in the background, as the initial synchronization does.
To check whether it has finished, see :doc:`known-issues`.

.. versionchanged:: 6.0.0

   Remove the stored versions before re-creating the subscription.

.. _configuration-provisioning-empty-database:

Empty the version 2 database
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Synchronizing all objects again adds and updates objects,
but it doesn't remove objects that the version 2 database still holds after they were deleted.
To remove them, empty the version 2 database while synchronizing all objects again:
run the commands in :ref:`configuration-provisioning-resync`,
but replace the ``TRUNCATE object_version`` command with the following command:

.. code-block:: console

    $ cd /etc/ucsschool/kelvin/
    $ PGPASSWORD="$(cat postgresql-kelvin.secret)" psql "$(cat postgresql-kelvin.uri)" \
        --username="$(cat postgresql-kelvin.username)" \
        --command='TRUNCATE school, "group", "user", object_version CASCADE'

The command reads the password from the file,
so the password doesn't appear on the command line or in the shell history.
It removes all schools, groups, and users, the data that belongs to them, and their stored versions.
It keeps the roles and the database schema.
Until the synchronization has finished,
the version 2 API returns only the objects that it has synchronized so far.

File locations
--------------

Log files
^^^^^^^^^

:file:`/var/log/univention/ucsschool-kelvin-rest-api` is a volume mounted into the docker container, so it can be accessed from the host.
The directory contains the file ``http.log``, which is the log of the HTTP-API (both ASGI server and API application)
and the file ``ucs-school-validation.log``, which is used to write sensitive information during the UCS\@school validation.

User object (import) configuration
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

:file:`/var/lib/ucs-school-import/configs` is a volume mounted into the docker container, so it can be accessed from the host.
The directory contains the file ``kelvin.json``, which is the top level configuration file for the UCS\@school import code that is executed as part of the *UCS\@school Kelvin REST API* that runs inside the Docker container when user objects are managed.


Python hooks
^^^^^^^^^^^^

:file:`/var/lib/ucs-school-import/kelvin-hooks` and :file:`/var/lib/ucs-school-lib/kelvin-hooks` are volumes mounted into the docker container, so they can be accessed from the host.
Their purpose is explained above in chapters `Python hooks for user object management (import hooks)`_ and `Python hooks for pre- and post-object-modification actions`_.


.. _`Python UDM REST Client`: https://udm-rest-client.readthedocs.io/en/latest/
