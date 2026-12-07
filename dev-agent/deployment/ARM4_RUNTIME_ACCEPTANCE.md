# ARM 4 runtime environment contract

Development only. No production activation is authorised by this document.

The protected root-owned runtime must be provisioned separately from candidate code.
Each target has a dedicated non-root UID and group with no supplementary groups.
The dependency environment, bootstrap, generation mount and unit definitions must
be independently reviewed and installed by the trusted operator. Candidate code
must be exposed read-only to the service without exposing the manager journal or
other generations. The current root-private generation store cannot be traversed
by the non-root process; an accepted read-only mount mapping is required.

The worker control server uses its existing private TLS endpoint 10.106.0.3:8443.
The bridge probe uses a proposed dedicated loopback listener 127.0.0.1:18080.
Existing production services must not be switched until their actual service
definitions, dependency versions, state paths, credentials and network policy
are inspected. The current Docker bridge deployment is not equivalent to the
proposed native ARM service. Do not start a second service on an existing port.

Required host acceptance: verified runtime dependencies and bootstrap hash,
read-only generation mapping, exact service UID and listener inode, TLS and
read-only ledger checks, fresh invocation, process identity, rollback rehearsal,
and isolation from trading, Docker and privileged executor paths. The worker
control server is not the privileged job executor; executor deployment is out
of scope for this adapter. No automatic approval or emergency stop change.

The execution gate remains closed. The environment descriptor is not a
production bootstrap or a command execution interface.
