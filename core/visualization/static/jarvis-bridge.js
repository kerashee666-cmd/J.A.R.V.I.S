/*
 * jarvis-bridge.js - the contract between a generated visualization and JARVIS.
 *
 * This file is served by the workbench to every visualization page. It is
 * deliberately tiny: it knows how to talk to the host, and nothing else.
 * Everything a visualization does - what it draws, how it behaves - belongs
 * in the page's own code.
 *
 * What a page must provide
 * -------------------------
 *   jarvis.ready()            call once, when the scene is on screen
 *   jarvis.on(name, fn)       handle one of the workbench's commands
 *   jarvis.set(partial)       publish scene / telemetry / params / status
 *   jarvis.log(text)          a line for the activity log
 *   jarvis.error(text)        something went wrong, in the page
 *
 * The host drives a page by calling jarvis._dispatch(command, args). It never
 * reaches into the page's variables, so a page stays free to organise itself
 * however it likes.
 */
(function () {
  "use strict";

  var handlers = {};
  var state = {
    scene: [], telemetry: [], params: {}, status: "",
    hierarchy: [], metrics: {}, quality: "", explode: 0,
    section: { enabled: false, axis: "x" }, selection: null, camera: {},
    playing: true
  };
  var readySent = false;

  function send(message) {
    var fn = window.__jarvisBridge;
    if (typeof fn !== "function") { return; }
    try { fn(message); } catch (err) { /* the host is gone; nothing to do */ }
  }

  function clone(value) {
    try { return JSON.parse(JSON.stringify(value)); } catch (err) { return value; }
  }

  function merge(partial) {
    if (!partial || typeof partial !== "object") { return; }
    if (partial.scene !== undefined) { state.scene = partial.scene; }
    if (partial.telemetry !== undefined) { state.telemetry = partial.telemetry; }
    if (partial.params !== undefined) {
      var params = state.params || {};
      var keys = Object.keys(partial.params);
      for (var i = 0; i < keys.length; i++) { params[keys[i]] = partial.params[keys[i]]; }
      state.params = params;
    }
    if (partial.status !== undefined) { state.status = String(partial.status); }
    if (partial.camera !== undefined) { state.camera = partial.camera; }
    if (partial.hierarchy !== undefined) { state.hierarchy = partial.hierarchy; }
    if (partial.metrics !== undefined) { state.metrics = partial.metrics; }
    if (partial.quality !== undefined) { state.quality = partial.quality; }
    if (partial.explode !== undefined) { state.explode = partial.explode; }
    if (partial.section !== undefined) { state.section = partial.section; }
    if (partial.selection !== undefined) { state.selection = partial.selection; }
    if (partial.playing !== undefined) { state.playing = !!partial.playing; }
    send({ type: "state", state: clone(state) });
  }

  var jarvis = {
    /** Register a handler for one command from the workbench. */
    on: function (name, fn) {
      if (typeof name !== "string" || typeof fn !== "function") { return jarvis; }
      (handlers[name] = handlers[name] || []).push(fn);
      return jarvis;
    },

    /** Publish part of the scene state. Only what is given is changed. */
    set: merge,

    /** Alias of set(), for code that reads better as a report. */
    report: merge,

    /** The current state, as a plain copy. */
    getState: function () { return clone(state); },

    /** Tell the host the scene is up and running. */
    ready: function () {
      if (readySent) { return; }
      readySent = true;
      send({ type: "ready", state: clone(state) });
    },

    /** A line for the activity log. */
    log: function (text) { send({ type: "log", text: String(text) }); },

    /** Something went wrong inside the page. */
    error: function (text) {
      send({ type: "error", text: String(text) });
      if (window.console && window.console.error) { window.console.error(text); }
    },

    /** Called by the host. Not for page code to call directly. */
    _dispatch: function (name, args) {
      var list = handlers[name] || [];
      var results = [];
      for (var i = 0; i < list.length; i++) {
        try { results.push(list[i](args || {})); }
        catch (err) {
          send({ type: "error", text: "command " + name + " failed: " + err });
        }
      }
      return Promise.all(results);
    }
  };

  window.jarvis = jarvis;
})();
