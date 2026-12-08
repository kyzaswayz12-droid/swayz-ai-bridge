# Owner PWA — ARM 5 security design

This is an unconnected development preview. It cannot approve or install a release.

Production must use a separately trusted HTTPS origin and fixed WebAuthn relying party ID. Enrolment is an independently authenticated one-time operator action; neither Slack nor the development worker can enrol or replace credentials. Require user verification and validate the origin, RP ID hash, authenticator flags, signature, credential identity and single-use challenge server-side using a reviewed WebAuthn implementation. Bind the random challenge to the full reviewed release fingerprint, host, target, installed baseline, action and expiry. An approval challenge cannot be used as a login challenge or for another release. Persist consumption atomically. Reject stale, substituted or replayed assertions. Treat backup/sync-capable passkeys according to an explicit owner policy; Face ID is not guaranteed by a user-verification flag.

Existing ARM 1 Ed25519 release and owner signature checks remain unchanged. A WebAuthn assertion is NOT a raw Ed25519 approval signature. Before any activation, review and implement an independent WebAuthn-aware admission authority and an exact one-use installation authorisation format. Do not give the bridge or development worker an owner signing key. No conversion service that signs solely on a Slack decision or login.

Serving requirements: HTTPS, restrictive CSP, no third-party scripts, no credential data in browser storage, no caching of authenticated release responses, no arbitrary command interfaces, separately controlled deployment of the trusted UI, explicit approval of hosting and enrolment. Add iOS Home Screen icon PNG assets and test actual Safari installation before acceptance. Do not expose the worker's private control listener publicly.

No production service, timer, signing key or domain is provisioned by this change.
