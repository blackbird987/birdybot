"use strict";

/** Draws what main.js says and sends back what was tapped. It decides nothing. */

const at = (id) => document.getElementById(id);
const PROBLEMS = {
  http: "This address has no https, and without it the microphone would not work. Turn https on for the bot first, then make a new link.",
  other: "This is not an address in a Tailscale network. It looks like https://pc.example.ts.net:8443.",
  code: "This is not a code. It has eight letters and digits.",
};

window.ownApp.onState((state) => {
  for (const main of document.querySelectorAll("main")) main.hidden = main.id !== state.screen;
  for (const host of document.querySelectorAll("[data-host]")) host.textContent = state.host ?? "";
  if (state.screen === "start") {
    at("text").value = state.text;
    at("code").value = state.code;
    at("problem").textContent = PROBLEMS[state.problem] ?? "";
    at("problem").hidden = !state.problem;
    at("back").hidden = !state.back;
    (state.problem === "code" || (state.text && !state.problem) ? at("code") : at("text")).focus();
  } else if (state.screen === "ask") {
    // Not a button: an Enter that is still down from the form would answer it.
    at("ask").querySelector("h1").focus();
  } else if (state.screen === "offline") {
    at("what").textContent = state.crashed ? "The page stopped" : "Can't reach the bot";
    at("hints").hidden = state.crashed;
    at("offline").querySelector("button").focus();
  }
});

document.querySelector("form").addEventListener("submit", (event) => {
  event.preventDefault();
  window.ownApp.act("look", at("text").value, at("code").value);
});
document.addEventListener("click", (event) => {
  const what = event.target.closest?.("[data-act]")?.dataset.act;
  if (what) window.ownApp.act(what);
});
