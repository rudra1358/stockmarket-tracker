/*
 * Alarm sounds, synthesised with the Web Audio API (no audio files needed).
 *
 * Browsers block audio until the user interacts with the page once, so
 * `AlarmSound.unlock()` is called on the first click / key press anywhere.
 * `AlarmSound.start(name, volume)` loops until `AlarmSound.stop()`.
 */
(function () {
  "use strict";

  let ctx = null;
  let master = null;
  let loopTimer = null;
  let playing = false;

  function ensureCtx() {
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      ctx = new AC();
      master = ctx.createGain();
      master.connect(ctx.destination);
    }
    return ctx;
  }

  function tone(freq, start, dur, type, gain, freqEnd) {
    const o = ctx.createOscillator();
    const g = ctx.createGain();
    o.type = type || "square";
    o.frequency.setValueAtTime(freq, start);
    if (freqEnd) o.frequency.linearRampToValueAtTime(freqEnd, start + dur);
    g.gain.setValueAtTime(0.0001, start);
    g.gain.exponentialRampToValueAtTime(gain || 0.5, start + 0.02);
    g.gain.setValueAtTime(gain || 0.5, start + dur - 0.04);
    g.gain.exponentialRampToValueAtTime(0.0001, start + dur);
    o.connect(g);
    g.connect(master);
    o.start(start);
    o.stop(start + dur + 0.02);
  }

  // Each pattern plays once and returns its length in seconds.
  const PATTERNS = {
    siren(t) {                                   // rising/falling wail
      tone(600, t, 0.55, "sawtooth", 0.45, 1300);
      tone(1300, t + 0.55, 0.55, "sawtooth", 0.45, 600);
      return 1.15;
    },
    alarm(t) {                                   // classic alarm-clock beeps
      for (let i = 0; i < 4; i++) tone(1046, t + i * 0.16, 0.1, "square", 0.5);
      return 1.0;
    },
    beacon(t) {                                  // two-tone emergency
      tone(880, t, 0.35, "square", 0.45);
      tone(660, t + 0.38, 0.35, "square", 0.45);
      return 0.85;
    },
    chime(t) {                                   // softer, still noticeable
      tone(1318, t, 0.25, "sine", 0.6);
      tone(1046, t + 0.22, 0.25, "sine", 0.6);
      tone(784, t + 0.44, 0.5, "sine", 0.6);
      return 1.4;
    },
    pulse(t) {                                   // fast urgent pulse
      for (let i = 0; i < 6; i++) tone(1500, t + i * 0.09, 0.05, "square", 0.5);
      return 0.75;
    },
  };

  const AlarmSound = {
    names: Object.keys(PATTERNS),

    get unlocked() { return !!ctx && ctx.state === "running"; },

    unlock() {
      const c = ensureCtx();
      if (c && c.state !== "running") c.resume().catch(() => {});
    },

    get playing() { return playing; },

    /** Play a sound in a loop until stop(). volume 0-100. */
    start(name, volume) {
      const c = ensureCtx();
      if (!c) return false;
      this.stop();
      c.resume().catch(() => {});
      master.gain.value = Math.max(0, Math.min(1, (volume == null ? 90 : volume) / 100));
      const pattern = PATTERNS[name] || PATTERNS.siren;
      playing = true;
      const loop = () => {
        if (!playing) return;
        const len = pattern(c.currentTime + 0.05);
        loopTimer = setTimeout(loop, (len + 0.35) * 1000);
      };
      loop();
      return c.state === "running";
    },

    /** Play one cycle (used by "Test sound"). */
    preview(name, volume) {
      const c = ensureCtx();
      if (!c) return;
      c.resume().catch(() => {});
      master.gain.value = Math.max(0, Math.min(1, (volume == null ? 90 : volume) / 100));
      (PATTERNS[name] || PATTERNS.siren)(c.currentTime + 0.05);
    },

    stop() {
      playing = false;
      if (loopTimer) clearTimeout(loopTimer);
      loopTimer = null;
    },
  };

  window.AlarmSound = AlarmSound;
})();
