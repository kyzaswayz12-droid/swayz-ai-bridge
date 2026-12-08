"use strict";
const info = document.getElementById("install-info");
const form = document.getElementById("enrollment");
const secretInput = document.getElementById("setup-secret");
const register = document.getElementById("register");
function decode(value) {
  if (typeof value !== "string" || !/^[A-Za-z0-9_-]+$/.test(value)) throw new Error("Invalid credential data");
  return Uint8Array.from(atob(value.replace(/-/g,"+").replace(/_/g,"/").padEnd(Math.ceil(value.length/4)*4,"=")), c=>c.charCodeAt(0));
}
function encode(value) {
  return btoa(Array.from(new Uint8Array(value),c=>String.fromCharCode(c)).join("")).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
}
async function api(path,body) {
  const response=await fetch("/api/owner/"+path,{method:body===undefined?"GET":"POST",
    credentials:"same-origin",cache:"no-store",redirect:"error",
    headers:body===undefined?{}:{"Content-Type":"application/json"},
    body:body===undefined?undefined:JSON.stringify(body)});
  if(!response.ok) throw new Error("Owner service rejected request");
  return response.json();
}
async function initialize() {
  if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
    info.textContent="Secure HTTPS and browser passkey support required."; return;
  }
  try {
    const capabilities=await api("capabilities");
    if(capabilities.execution_authorised!==false) throw new Error("Unexpected authority");
    if(capabilities.enrollment_enabled===true){
      form.hidden=false;
      info.textContent="Use the privately supplied one-time setup code to register your passkey.";
    } else info.textContent="Owner registration is not enabled.";
  } catch {
    info.textContent="Owner API unavailable. No installation authority.";
  }
}
form.addEventListener("submit",async event=>{
  event.preventDefault();
  if(register.disabled || form.hidden) return;
  register.disabled=true;
  let secret=secretInput.value;
  secretInput.value="";
  try {
    const options=await api("enrollment/options",{setup_secret:secret});
    if(options.rp.id!==location.hostname || options.authenticatorSelection.userVerification!=="required")
      throw new Error("Unexpected relying party");
    options.challenge=decode(options.challenge);
    options.user.id=decode(options.user.id);
    const credential=await navigator.credentials.create({publicKey:options});
    if(!credential || credential.type!=="public-key") throw new Error("Registration cancelled");
    const result=await api("enrollment/finish",{setup_secret:secret,credential:{
      id:credential.id,rawId:encode(credential.rawId),type:credential.type,response:{
        clientDataJSON:encode(credential.response.clientDataJSON),
        attestationObject:encode(credential.response.attestationObject)}}});
    if(result.state!=="owner_enrolled_not_authorised" || result.execution_authorised!==false)
      throw new Error("Unconfirmed registration");
    info.textContent="Owner passkey registered. Installation remains disabled.";
    form.hidden=true;
  } catch {
    info.textContent="Registration not confirmed. Contact the independent operator before retrying.";
  } finally {secret="";register.disabled=false;}
});
initialize();
