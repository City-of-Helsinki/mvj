# Plotsearch and Forms Retirement

Plotsearch, area search, and dynamic application forms are retired from this
Leasing deployment. Their source, tests, templates, fixtures, and historical
migrations remain temporarily to establish an archival retirement commit before
source removal. They are not functional applications in the current deployment.
There is no plan to resume development of these implementations.

## Archival Checkpoint

Commit the runtime disconnection, cleanup migrations, tests, and this guide
together before deleting the old application source in a separate change.
This keeps the tested Leasing-only boundary distinguishable from source removal
and preserves the retired implementation in Git history without retaining it
indefinitely in the working tree.

This checkpoint is an archival reference, not a runnable standalone application.
Leasing no longer imports the retired runtime code, but that code still contains
historical Leasing dependencies. Recovering the source from this commit would
not reconnect it automatically or restore data removed by the cleanup migrations.
Use the parent commit for the previous integrated implementation, and a database
and attachment backup if the previous application data is needed.

## Runtime Boundary

- Leasing history contains leases and `RelatedLease` edges only. Application
  nodes and application associations are no longer returned by lease endpoints.
- Plotsearch/forms private and public routes, application PDFs, public UI data,
  and the application-owned WMS proxy are removed.
- The GDPR endpoint remains at `/v1/pub/gdpr-api/v1/profiles/<uuid>`, with its
  existing scope, strong-authentication, and profile-ownership checks. It returns
  user profile fields without retired application relations, and returns 204 for
  unknown profiles. Authorized deletion and dry-run deletion remain supported.
- Empty app configurations in `utils.retired_apps` retain the `forms` and
  `plotsearch` labels solely to discover and run their historical migrations.
  No retired runtime models, admin pages, signals, translations, or management
  commands are loaded. Do not replace these configurations with the original apps.
- Shared Leasing models, decisions, land data, service units, reference data,
  lease application receipt metadata, and lease-to-lease history remain intact.
- Application-only tests are excluded from the active suite. Shared application
   fixtures are retained in `plotsearch/tests/legacy_fixtures.py` for this archival
   checkpoint only.

## Destructive Deployment

Back up the database and application attachment storage before deployment.
These migrations intentionally discard application data and are irreversible.
Reverting the code does not restore deleted application data.

1. Stop old API processes, batchrun schedulers, and Django Q workers. Do not run
   old application code concurrently with these migrations.
2. Inspect outstanding Django Q tasks and schedules, including external broker
   queues, and remove application-only tasks. In particular, remove queued calls
   to `update_plotsearch_stage`, application form generation, application email
   processing, and scans of retired attachments. Already running work must stop.
3. Deploy the retired runtime configuration and inspect the migration plan from
   the API repository root with `python manage.py migrate --plan`.
4. Run `python manage.py migrate`. Plotsearch migration 0046 disables legacy
   application command schedules, deletes their batchrun queue items, soft-deletes
   their command/job definitions, removes retired file-scan rows and permissions,
   drops `entry_view`, and deletes plotsearch tables. Forms migration 0029 then
   deletes forms tables. Their many-to-many tables and cross-app foreign keys
   are removed too. No Leasing business tables are deleted.
5. Run `python manage.py check` and the normal deployment checks, then restart
   the remaining API processes and workers. Retired URLs should return 404.

Historical audit entries, content types, job execution logs, and migration records
are deliberately retained. Attachment binaries are not deleted by schema
migrations: their retention or deletion requires a separate approved storage
operation. The migrations do not flush shared queues or delete unrelated jobs.

## Subsequent Source Removal

Plan source removal only after the archival retirement commit exists. Delete the
retired runtime implementation and application-only assets and tests in a
separate change. Keep the active GDPR compatibility endpoint and its tests in
Leasing. Move this deployment guide to a maintained location if its containing
directory is removed.

Keep the migration-only app labels in this repository until a separately
reviewed migration-history change makes them unnecessary. Source removal must
preserve historical migration discovery and imports, the cleanup migrations,
and upgrade support for existing databases. Do not delete migration directories
just because the runtime apps are retired.

Historical upload-path and identifier functions live directly in each migration
that needs them; there are no shared migration-helper modules or archived
live-model imports. The retirement migration test executes the destructive
operations in a temporary PostgreSQL schema and checks Leasing table preservation.
