//! B4-2 timer domain: two registries (GM.Timers vs native timer) + native_timer_survives_reset.
//!
//! Design ref: design.md §"Mock Runtime 架构" (timer row) + gmod-guardrails.md G2#2.
//!
//! G2#2 trap: native `timer.Create`/`timer.Simple` survives across rounds (ResetTimers only
//! clears GM.Timers). The correct API is `GM:Timer` / `GM:TimerSimple`.

use crate::mock::high_anomaly;
use crate::report::{Anomaly, SourceLoc};
use crate::value::SymbolicValue;

use super::hook::is_gamemode_file;

pub struct TimerDomain {
    pub native: Vec<NativeTimer>,
    pub gm: Vec<String>,
    anomalies: Vec<Anomaly>,
}

#[derive(Clone, Debug)]
pub struct NativeTimer {
    pub name: String,
    pub kind: NativeTimerKind,
    pub loc: Option<SourceLoc>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NativeTimerKind {
    Create,
    Simple,
}

impl TimerDomain {
    pub fn new() -> Self {
        Self {
            native: Vec::new(),
            gm: Vec::new(),
            anomalies: Vec::new(),
        }
    }

    pub fn native_call(
        &mut self,
        method: &str,
        args: &[SymbolicValue],
        file: &str,
        loc: Option<SourceLoc>,
    ) {
        let kind = match method {
            "Create" => NativeTimerKind::Create,
            "Simple" => NativeTimerKind::Simple,
            _ => return,
        };
        let name = if kind == NativeTimerKind::Create {
            string_arg(args.first()).unwrap_or_else(|| "<timer.Create>".into())
        } else {
            "<timer.Simple>".into()
        };
        self.native.push(NativeTimer {
            name: name.clone(),
            kind,
            loc: loc.clone(),
        });
        if is_gamemode_file(file) {
            let api = match kind {
                NativeTimerKind::Create => "timer.Create",
                NativeTimerKind::Simple => "timer.Simple",
            };
            self.anomalies.push(high_anomaly(
                "native_timer_survives_reset",
                format!(
                    "{api}(\"{name}\") in a gamemode file: native timers survive ResetTimers, so this \
                     timer fires across rounds/submodes where its assumptions may no longer hold"
                ),
                "use GM:Timer / GM:TimerSimple so the timer is cleared on ResetTimers (round end)",
                loc,
            ));
        }
    }

    pub fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        std::mem::take(&mut self.anomalies)
    }
}

impl Default for TimerDomain {
    fn default() -> Self {
        Self::new()
    }
}

fn string_arg(v: Option<&SymbolicValue>) -> Option<String> {
    match v? {
        SymbolicValue::Concrete(crate::value::LuaValue::String(s)) => Some(s.clone()),
        _ => None,
    }
}
