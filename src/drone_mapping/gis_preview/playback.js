"use strict";

window.createPlayback = function (info, times, select) {
  const panel = document.getElementById("playback-panel");
  const video = document.getElementById("video-player");
  const status = document.getElementById("playback-status");
  const source = info.preview ? "Compatible preview" : "Original MP4";
  const codec = info.codec ? " (" + info.codec + ")" : "";
  const bookmarks = document.getElementById("bookmark-controls");
  const mark = document.getElementById("bookmark-mark");
  const undo = document.getElementById("bookmark-undo");
  const timeline = document.getElementById("bookmark-timeline");
  const feedback = document.getElementById("bookmark-status");
  let entries = [], lastDeleted, busy = false, bookmarkTime;
  let current = 0;
  let programmatic = null;

  function seekFrame() {
    if (!Number.isFinite(video.duration) || !video.duration) return;
    const target = Math.min(times[current], Math.max(0, video.duration - 0.001));
    if (Math.abs(video.currentTime - target) <= 0.008) return;
    programmatic = target;
    video.currentTime = target;
  }

  function selectTime() {
    const time = video.currentTime;
    let left = 0, right = times.length - 1;
    while (left < right) {
      const middle = (left + right) >> 1;
      if (times[middle] < time) left = middle + 1;
      else right = middle;
    }
    const index = left && time - times[left - 1] <= times[left] - time ? left - 1 : left;
    select(index, "video");
  }

  function renderBookmarks() {
    mark.disabled = busy || !Number.isFinite(video.duration) || video.seeking;
    undo.disabled = busy || !lastDeleted;
    const range = video.duration || info.duration || times.at(-1);
    const strip = document.createElement("div");
    strip.className = "bookmark-strip";
    const list = document.createElement("ul");
    for (const item of entries) {
      const time = (item.time_ms / 1000).toFixed(3) + " s";
      const jump = () => {
        video.pause();
        panel.open = true;
        bookmarkTime = item.time_ms / 1000;
        if (Number.isFinite(video.duration)) seekBookmark();
        else if (!video.getAttribute("src")) video.src = info.source;
      };
      const pin = document.createElement("button");
      pin.type = "button";
      pin.style.left = 100 * Math.min(1, item.time_ms / 1000 / (range || 1)) + "%";
      pin.title = "Marked frame at " + time + " · " + item.reason;
      pin.setAttribute("aria-label", pin.title);
      pin.onclick = jump;
      strip.append(pin);
      const row = document.createElement("li");
      const open = document.createElement("button");
      open.textContent = time;
      open.onclick = jump;
      const remove = document.createElement("button");
      remove.textContent = "Delete mark";
      remove.disabled = busy;
      remove.onclick = () => request({action: "delete", id: item.id});
      row.append(open, " " + [item.reason, item.creator, item.note].filter(Boolean).join(" · ") + " ", remove);
      list.append(row);
    }
    timeline.replaceChildren(...(entries.length ? [strip, list] : []));
  }

  function seekBookmark() {
    const target = Math.min(bookmarkTime, video.duration);
    bookmarkTime = undefined;
    programmatic = null;
    video.currentTime = target;
  }

  async function request(payload) {
    if (busy) return;
    busy = true;
    renderBookmarks();
    try {
      const response = await fetch("/frame-bookmarks", payload && {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Bookmark request failed.");
      entries = data.bookmarks;
      lastDeleted = data.undo;
      if (payload) feedback.textContent = {
        mark: "Frame marked for review.", delete: "Mark deleted.", undo: "Mark restored.",
      }[payload.action];
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      busy = false;
      renderBookmarks();
    }
  }

  if (info.bookmarks) {
    const value = (name) => document.getElementById("bookmark-" + name).value.trim();
    bookmarks.hidden = false;
    mark.onclick = () => {
      video.pause();
      const creator = value("creator"), reason = value("reason");
      if (!creator || !reason) {
        feedback.textContent = "Enter the creator and reason to mark this frame.";
        return;
      }
      request({action: "mark", id: crypto.randomUUID(), time_ms: Math.round(video.currentTime * 1000),
        creator, reason, note: value("note")});
    };
    undo.onclick = () => request({action: "undo", id: lastDeleted});
    request();
    video.addEventListener("seeking", () => { mark.disabled = true; });
  }
  panel.hidden = false;
  panel.addEventListener("toggle", () => {
    if (panel.open && !video.getAttribute("src")) video.src = info.source;
    if (!panel.open) video.pause();
  });
  video.addEventListener("loadedmetadata", () => {
    status.textContent = source + codec + " · Seek selects the nearest annotation time.";
    if (bookmarkTime !== undefined) seekBookmark();
    else seekFrame();
    if (info.bookmarks) renderBookmarks();
  });
  video.addEventListener("seeked", () => {
    const internal = programmatic !== null && Math.abs(programmatic - video.currentTime) < 0.025;
    programmatic = null;
    if (!internal) selectTime();
    if (info.bookmarks) mark.disabled = busy;
  });
  video.addEventListener("timeupdate", () => {
    if (!video.paused && !video.seeking && programmatic === null) selectTime();
  });
  video.addEventListener("error", () => {
    const reason = {
      1: "Playback was interrupted.",
      2: "The browser could not read the local video stream.",
      3: "The browser could not decode this video stream.",
      4: "The browser does not support this MP4 codec or profile.",
    }[video.error?.code] || "The browser could not open this video.";
    status.textContent = source + codec + " · " + reason +
      " Use --preview-video with a local H.264/yuv420p MP4 on the same timeline. Frame editing uses the original.";
  });
  return {
    frame(index, preserveTime = false) {
      current = index;
      if (!preserveTime) seekFrame();
    },
    pause() { video.pause(); },
  };
};
