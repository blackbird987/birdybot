"use strict";

/** For the own screens alone. The page of the bot has no preload at all. */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ownApp", {
  act: (what, text = "", code = "") => ipcRenderer.send("own-app:act", what, text, code),
  onState: (draw) => ipcRenderer.on("own-app:state", (_event, state) => draw(state)),
});
