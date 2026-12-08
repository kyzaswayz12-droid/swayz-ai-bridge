"use strict";
// Development preview: do not request credentials or perform network actions.
const info = document.getElementById("install-info");
if (!window.isSecureContext) {
  info.textContent = "HTTPS required for passkey authentication and secure Home Screen installation.";
} else if (!window.PublicKeyCredential) {
  info.textContent = "Passkey support is unavailable in this browser.";
} else {
  info.textContent = "Browser supports WebAuthn. Owner enrolment is not yet connected.";
}
// Do not cache approval documents, challenges or signatures with a service worker.
