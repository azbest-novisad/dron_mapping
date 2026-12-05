"use strict";

window.createPlayback = function (info, times, select) {
  const panel = document.getElementById("playback-panel");
  const video = document.getElementById("video-player");
  const status = document.getElementById("playback-status");
  const source = info.preview ? "Compatible preview" : "Original MP4";
  const codec = info.codec ? " (" + info.codec + ")" : "";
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

  panel.hidden = false;
  panel.addEventListener("toggle", () => {
    if (panel.open && !video.getAttribute("src")) video.src = info.source;
    if (!panel.open) video.pause();
  });
  video.addEventListener("loadedmetadata", () => {
    status.textContent = source + codec + " · Seek selects the nearest annotation time.";
    seekFrame();
  });
  video.addEventListener("seeked", () => {
    const internal = programmatic !== null && Math.abs(programmatic - video.currentTime) < 0.025;
    programmatic = null;
    if (!internal) selectTime();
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
