#!/usr/bin/env bash
# Unit tests for 0060-network-wifi-ux (unmasked Wi-Fi password entry and
# scan-stable network list in Omarchy's shell network panel).
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
APPLIER="$REPO_ROOT/src/omarchy-deck-patches/omarchy-deck-apply-patches"
PATCH="$REPO_ROOT/src/omarchy-deck-patches/patches/0060-network-wifi-ux.patch"
META="$REPO_ROOT/src/omarchy-deck-patches/patches/0060-network-wifi-ux.meta"
PKG_PATCH="$REPO_ROOT/iso/overlay/configs/deck/pkgbuilds/omarchy-deck/0060-network-wifi-ux.patch"
PKG_META="$REPO_ROOT/iso/overlay/configs/deck/pkgbuilds/omarchy-deck/0060-network-wifi-ux.meta"
FIXTURE="$REPO_ROOT/test/fixtures/t12-omarchy-c668141e9c42"
PANEL_REL="shell/plugins/panels/network/Panel.qml"

pass() { printf 'ok - %s\n' "$1"; }
fail() { printf 'not ok - %s\n' "$1"; [[ -n ${2:-} ]] && printf '%s\n' "$2" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

for f in "$PATCH" "$META" "$PKG_PATCH" "$PKG_META" "$FIXTURE/$PANEL_REL"; do
  [[ -f $f ]] || fail "required asset exists: $f"
done
cmp -s "$PATCH" "$PKG_PATCH" || fail "PKGBUILD copy of 0060 patch matches canonical src/"
cmp -s "$META" "$PKG_META" || fail "PKGBUILD copy of 0060 meta matches canonical src/"
pass "0060 patch/meta exist and PKGBUILD copies are byte-identical"

# Apply 0060 via the real applier against a fresh copy of the pinned fixture
root="$work/root"
pdir="$work/patches"
mkdir -p "$root/$(dirname "$PANEL_REL")" "$pdir"
cp "$FIXTURE/$PANEL_REL" "$root/$PANEL_REL"
cp "$PATCH" "$META" "$pdir/"

"$APPLIER" --root "$root" --patch-dir "$pdir" --state-file "$work/state.json" >/dev/null \
  || fail "0060 applies cleanly and passes post-conditions + qmllint"
"$APPLIER" --root "$root" --patch-dir "$pdir" --state-file "$work/state.json" >/dev/null \
  || fail "0060 is idempotent on re-run"
pass "0060 applies cleanly, passes post-conditions/qmllint, and is idempotent"

patched="$root/$PANEL_REL"
[[ $(grep -cE '^[[:space:]]*password: true$' "$patched") -eq 0 ]] \
  || fail "no masked password: true remains in patched Panel.qml"
[[ $(grep -cE '^[[:space:]]*password: false$' "$patched") -eq 1 ]] \
  || fail "pwField sets password: false (unmasked)"
pass "Wi-Fi passphrase field is unmasked (password: false)"

# Behavioural tests of the extracted JS logic in Node (when node is installed)
if command -v node >/dev/null 2>&1; then
  node - "$patched" <<'NODE'
const fs = require("fs");
const assert = require("assert");
const qml = fs.readFileSync(process.argv[2], "utf8");

function extractFunction(src, name) {
  const start = src.indexOf(`function ${name}(`);
  assert(start !== -1, `missing function ${name} in patched Panel.qml`);
  let i = src.indexOf("{", start);
  let depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated function ${name}`);
}

const fnSrc = [
  extractFunction(qml, "setScannerEnabled"),
  extractFunction(qml, "mergeStableWifiRows"),
  extractFunction(qml, "wifiRowsVisuallyEqual"),
  extractFunction(qml, "syncWifiNetworks"),
].join("\n\n");

function makeHarness() {
  const deferredCallbacks = [];
  const state = {
    opened: true,
    wifiDevice: { scannerEnabled: false },
    scannerDevice: null,
    wifiNetworkObjects: [],
    _wifiNetworks: [],
    wifiNetworksSets: 0,
    scanning: true,
    wifiStationAvailable: false,
    wifiSyncDeferred: false,
    wifiResetOrder: true,
    wifiSyncing: false,
    passwordSsid: "",
    actionKind: "",
    selectedIndex: -1,
    completedChecks: [],
    wifiListView: {
      contentY: 0,
      contentHeight: 900,
      height: 240,
      moving: false,
      dragging: false,
    },
  };

  Object.defineProperty(state, "wifiNetworks", {
    get() { return state._wifiNetworks; },
    set(v) {
      state.wifiNetworksSets++;
      state._wifiNetworks = v;
      // Simulate Qt Quick ListView resetting contentY to 0 on JS-array model replacement!
      state.wifiListView.contentY = 0;
    },
  });

  const Model = {
    wifiRow(n) {
      return {
        connected: !!n.connected,
        known: !!n.known,
        ssid: n.name || "",
        signal: Math.round((n.signalStrength || 0) * 100),
        security: n.security || "psk",
      };
    },
    sortWifiRows(rows) {
      return rows.slice().sort((a, b) => {
        if (a.connected !== b.connected) return a.connected ? -1 : 1;
        if (a.known !== b.known) return a.known ? -1 : 1;
        return b.signal - a.signal;
      });
    },
  };

  const Qt = {
    callLater(fn) { deferredCallbacks.push(fn); },
  };

  function flushDeferred() {
    while (deferredCallbacks.length) deferredCallbacks.shift()();
  }

  function wifiIconFor(strength) {
    const icons = ["0", "1", "2", "3", "4"];
    const idx = Math.max(0, Math.min(4, Math.ceil(strength / 20) - 1));
    return icons[idx];
  }

  function checkActionCompletion(net) {
    state.completedChecks.push(net.name);
  }

  function wifiIndexForSsid(ssid) {
    for (let i = 0; i < state.wifiNetworks.length; i++) {
      if (state.wifiNetworks[i].ssid === ssid) return i;
    }
    return -1;
  }

  const factory = new Function(
    "root", "Model", "Qt", "wifiIconFor", "checkActionCompletion", "wifiIndexForSsid",
    `with (root) {\n${fnSrc}\nreturn { setScannerEnabled, mergeStableWifiRows, wifiRowsVisuallyEqual, syncWifiNetworks };\n}`
  );
  const fns = factory(state, Model, Qt, wifiIconFor, checkActionCompletion, wifiIndexForSsid);
  return { state, fns, flushDeferred };
}

function makeNetworks(count) {
  const out = [];
  for (let i = 0; i < count; i++) {
    out.push({
      name: `Net-${String(i).padStart(2, "0")}`,
      connected: i === 0,
      known: i < 2,
      signalStrength: Math.max(0.1, (95 - i * 3) / 100),
      security: "psk",
    });
  }
  return out;
}

// 1. Initial open sorts cleanly by connected -> known -> signal
const { state, fns, flushDeferred } = makeHarness();
state.wifiNetworkObjects = makeNetworks(25);
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworks.length, 25);
assert.strictEqual(state.wifiNetworks[0].ssid, "Net-00");
assert.strictEqual(state.wifiNetworks[1].ssid, "Net-01");
assert.strictEqual(state.wifiNetworks[2].ssid, "Net-02");
assert.strictEqual(state.wifiNetworksSets, 1);

// 2. User scrolls down to row 15 (contentY = 420) and selects it
state.wifiListView.contentY = 420;
state.selectedIndex = 15;

// 3. Rescan arrives with minor signal jitter (same bar bucket) -> NO redraw, NO scroll jump!
state.wifiNetworkObjects[15].signalStrength = 0.49; // 49 vs 50, both bucket 2
state.wifiNetworkObjects[16].signalStrength = 0.51; // slightly higher signal than 15!
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworksSets, 1, "signal jitter within same bucket must not redraw");
assert.strictEqual(state.wifiListView.contentY, 420, "contentY untouched when no redraw");

// 4. Rescan discovers a brand new strong network AND crosses a bar bucket ->
//    existing order stays frozen, new network appends at bottom, contentY preserved!
state.wifiNetworkObjects.push({
  name: "New-Strong-AP",
  connected: false,
  known: false,
  signalStrength: 0.99,
  security: "psk",
});
fns.syncWifiNetworks();
flushDeferred();
assert.strictEqual(state.wifiNetworksSets, 2);
assert.strictEqual(state.wifiNetworks[15].ssid, "Net-15", "existing row must not move");
assert.strictEqual(state.wifiNetworks[25].ssid, "New-Strong-AP", "newly discovered AP appends at bottom");
assert.strictEqual(state.wifiListView.contentY, 420, "contentY preserved across rescan redraw");
assert.strictEqual(state.selectedIndex, 15, "selectedIndex still points at Net-15");

// 5. While password prompt is open, scanner pauses and rescans are deferred (still checking completion!)
state.passwordSsid = "Net-15";
fns.setScannerEnabled(true);
assert.strictEqual(state.wifiDevice.scannerEnabled, false, "scanner paused while password prompt open");
state.completedChecks = [];
state.wifiNetworkObjects.push({
  name: "Another-AP",
  connected: false,
  known: false,
  signalStrength: 0.88,
  security: "psk",
});
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworksSets, 2, "rescan must not redraw while password prompt open");
assert.strictEqual(state.wifiSyncDeferred, true, "deferred flag set");
assert(state.completedChecks.includes("Net-15"), "checkActionCompletion still ran");
assert.strictEqual(state.wifiListView.contentY, 420, "scroll position untouched while typing");

// 6. While connecting (actionKind === 'connect'), rescans still defer and check completion
state.passwordSsid = "";
state.actionKind = "connect";
state.completedChecks = [];
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworksSets, 2, "rescan deferred while action in flight");
assert(state.completedChecks.includes("Net-15"), "checkActionCompletion still ran while connecting");

// 7. While user is dragging/moving ListView, rescans defer
state.actionKind = "";
state.wifiListView.moving = true;
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworksSets, 2, "rescan deferred while scrolling");
state.wifiListView.moving = false;
fns.syncWifiNetworks();
flushDeferred();
assert.strictEqual(state.wifiNetworksSets, 3, "deferred sync flushes once idle");
assert.strictEqual(state.wifiListView.contentY, 420, "contentY still preserved after flush");

// 8. Closing & reopening resets order so strong new AP sorts to top of Other section
state.wifiResetOrder = true;
fns.syncWifiNetworks();
assert.strictEqual(state.wifiNetworks[2].ssid, "New-Strong-AP", "re-opening sorts freshly by signal");

console.log("ok - node behavioural assertions for scan-stable Wi-Fi list passed");
NODE
fi

echo "ALL markydeck Wi-Fi panel UX TESTS PASSED"
