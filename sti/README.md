# Swayz Trading Intelligence research lab

STI 2 foundation. Separate from the production learner and frozen experiments.
The knowledge bank stores content-addressed evidence and append-only metadata
for market evidence, datasets, experiments, models, evaluations and research
findings. Records carry source commit, creation time, artifact digests and
parent records. All records are research-only and convey no execution authority.

Use a newly provisioned private directory named sti-research, owned by a
dedicated research account. The SQLite database is separate from paper.sqlite3.
Do not run this library against the production learner database. There is no
automatic importer, network access, exchange execution, paid model call, timer
or deployment entry point. No actual historical market evidence is imported.

The database uses hashes, immutable-record triggers and bounded blobs (16 MiB
per blob). This is not tamper-proof against its owner, not a WORM archive and
not a backup system. Storage quotas, snapshot/backup verification, access control,
source authenticity, schema-specific dataset validation, point-in-time
availability checks and frozen-test exclusion are required before real evidence
ingestion. Metadata provenance is asserted by the caller and must be validated
by a subsequent controlled importer. Do not deserialize arbitrary model code.
Research findings from GPT and Claude will require recorded supporting evidence
and independent evaluation, not automatic promotion.

Next: a read-only evidence export/import contract, explicit temporal splits,
dataset manifests, integrity tests, then baseline model comparison.
