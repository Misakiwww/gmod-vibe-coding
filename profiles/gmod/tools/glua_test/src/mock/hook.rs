//! B4-1 hook domain: hook.Add/Run/Call registry + cross_gamemode_hook_leak detection.
//!
//! Design ref: design.md §"Mock Runtime 架构" (hook row) + gmod-guardrails.md G2#1.
//!
//! G2#1 trap: inside a gamemode (submode) file, a bare `hook.Add` leaks across submodes —
//! the correct API is `GM.HookGamemode`.

use crate::mock::high_anomaly;
use crate::report::{Anomaly, SourceLoc};
use crate::value::SymbolicValue;

#[derive(Clone, Debug)]
pub struct HookEntry {
    pub event: String,
    pub id: String,
    pub loc: Option<SourceLoc>,
}

pub struct HookDomain {
    pub listeners: Vec<HookEntry>,
    anomalies: Vec<Anomaly>,
}

impl HookDomain {
    pub fn new() -> Self {
        Self {
            listeners: Vec::new(),
            anomalies: Vec::new(),
        }
    }

    pub fn add(&mut self, args: &[SymbolicValue], file: &str, loc: Option<SourceLoc>) {
        let event = string_arg(args.first()).unwrap_or_default();
        let id = string_arg(args.get(1)).unwrap_or_default();
        self.listeners.push(HookEntry {
            event: event.clone(),
            id: id.clone(),
            loc: loc.clone(),
        });
        if is_gamemode_file(file) {
            self.anomalies.push(high_anomaly(
                "cross_gamemode_hook_leak",
                format!(
                    "bare hook.Add(\"{event}\", \"{id}\") in a gamemode file leaks across submodes: \
                     the listener survives submode switches instead of being scoped to the current mode"
                ),
                "use GM.HookGamemode (or GM:HookGamemode) so the hook is scoped to the active submode",
                loc,
            ));
        }
    }

    pub fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        std::mem::take(&mut self.anomalies)
    }
}

impl Default for HookDomain {
    fn default() -> Self {
        Self::new()
    }
}

pub(crate) fn is_gamemode_file(file: &str) -> bool {
    let norm = file.replace('\\', "/");
    norm.contains("/gamemodes/") || norm.starts_with("gamemodes/")
}

fn string_arg(v: Option<&SymbolicValue>) -> Option<String> {
    match v? {
        SymbolicValue::Concrete(crate::value::LuaValue::String(s)) => Some(s.clone()),
        _ => None,
    }
}
