import test from "node:test";
import assert from "node:assert/strict";
import { DEFAULT_THEME, resolveChoice } from "../frontend/src/theme/themes";

test("Fairycore is the default and Auto follows the device appearance", () => {
  assert.equal(DEFAULT_THEME, "fairy");
  assert.equal(resolveChoice("auto", false), "fairy");
  assert.equal(resolveChoice("auto", true), "moonlit");
});
