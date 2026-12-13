import { test } from "node:test";
import assert from "node:assert/strict";
import { normalizeCookie, shouldPaste } from "../../src/connection/pasteLogin.js";

test("normalizeCookie: a bare value, name=value, or a whole Cookie header", () => {
  assert.equal(normalizeCookie("  s%3Aabc.def  "), "overleaf_session2=s%3Aabc.def");
  assert.equal(normalizeCookie('"s%3Aabc.def"'), "overleaf_session2=s%3Aabc.def");
  assert.equal(normalizeCookie("\x1b[200~s%3Aabc\x1b[201~"), "overleaf_session2=s%3Aabc");
  assert.equal(normalizeCookie("overleaf_session2=s%3Aabc"), "overleaf_session2=s%3Aabc");
  assert.equal(normalizeCookie("Cookie: GCLB=x; overleaf_session2=s%3Aabc"), "GCLB=x; overleaf_session2=s%3Aabc");
});

test("normalizeCookie: rejects empty input and other cookies", () => {
  assert.throws(() => normalizeCookie("   "), /nothing was pasted/);
  assert.throws(() => normalizeCookie("GCLB=xyz"), /doesn't look like/);
  assert.throws(() => normalizeCookie("two words"), /doesn't look like/);
});

test("shouldPaste: OL_LOGIN decides; else no display on Linux means paste", async () => {
  const saved = { ...process.env };
  try {
    process.env.OL_LOGIN = "paste";
    assert.equal(await shouldPaste(), true);
    process.env.OL_LOGIN = "browser";
    assert.equal(await shouldPaste(), false);
    delete process.env.OL_LOGIN;
    if (process.platform === "linux") {
      delete process.env.DISPLAY;
      delete process.env.WAYLAND_DISPLAY;
      process.env.OL_BROWSER = "/nonexistent/chrome";
      assert.equal(await shouldPaste(), true);
    }
  } finally {
    process.env = saved;
  }
});
