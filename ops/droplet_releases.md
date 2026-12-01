# Swayz application releases

Enroll each host once by running the commit-pinned droplet_releases.py installer as its administrator. An existing installation of the pinned staging runner is reused. Enrollment starts staging and release checks. It posts ENROLLED to the existing private health channel, then BASELINE VERIFIED after comparing the installed application files with GitHub. Production activation begins only on an approved change.

## Operator sequence

1. Commit the proposed change on `ops/swayz-stage-bridge` or `ops/swayz-stage-learner`. Keep database formats backward-compatible. Changes requiring a data migration, dependency upgrade, new secret, service definition or system administration require their own rollout.
2. Open a pull request from that staging branch into the corresponding `ops/swayz-release-bridge` or `ops/swayz-release-learner`. Keep the staging branch after merging. Check GitHub CI and the target droplet's private PASSED and READY messages for the exact head commit.
3. In the conversation, provide the target, changes, full commit, PR and test results. Obtain the owner's explicit approval for that revision on that host. A new commit needs fresh approval.
4. Merge through the connected owner's GitHub account, using a merge commit and the expected full head SHA. The GitHub merge is the authorization the droplet can verify. The conversation approval is enforced by the operator. The owner can also perform this merge directly on GitHub.
5. Verify the LIVE receipt and the subsequent application health report in the private channel. Report the real result. A receipt marked ROLLED BACK means the preceding application passed its health check again. A recovery that could not verify health posts a needs-attention alert and retries. A release action that did not reach the droplet does not establish deployment.

## Scope and recovery

The bridge retains its runtime image, environment, credentials and endpoints. Docker switches its application directory and retains its preceding container. Local HTTP and Docker health must pass and the worker must report STOP engaged. The learner retains its existing interpreter, virtual environment and systemd schedule. A release mounts its tested trading package only inside the tick and training service. Capture, watchdog and the executor use their existing installations. A successful, fresh paper-ledger tick and resumed timers are required. Rollback restores code and service configuration. Paper-ledger and bridge database writes persist across a code rollback.

The service checks GitHub's authenticated merge identity, both repository identities, role branches, merge parentage, exact tested tree and recency. It checks that application files match the expected installed baseline. Staging and release services share a lock. An interrupted switch restores the previous application on the next poll before another release is processed. A failed revision is consumed once. Fix the cause on the staging branch and approve the new revision. Each host reports separately. A two-host change can therefore have different outcomes on the two hosts.

The release timer is `swayz-app-releases.timer`. The host-local journal is available under `swayz-app-releases.service`. For a later intentional revert, stage the revert as a new commit and use the same tests and approval sequence.
