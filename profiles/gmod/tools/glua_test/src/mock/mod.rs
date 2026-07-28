//! MockRuntime trait + GmodRuntime (composite of all six domains).
//!
//! Design ref: design.md §"Mock Runtime 架构" and §"组件 3:GMod Mock Runtime".

pub mod gamemode;
pub mod gm_globals;
pub mod hook;
pub mod net;
pub mod timer;
pub mod vgui;

use crate::report::{Anomaly, Severity, SourceLoc};
use crate::value::{LuaValue, SymbolicValue};

#[derive(Clone, Debug)]
pub enum MockOutcome {
    Value(SymbolicValue),
    SideEffect,
    Unknown(String),
}

pub trait MockRuntime {
    fn invoke_global(
        &mut self,
        name: &str,
        args: &[SymbolicValue],
        loc: Option<SourceLoc>,
    ) -> MockOutcome;

    fn invoke_method(
        &mut self,
        receiver: &LuaValue,
        method: &str,
        args: &[SymbolicValue],
        loc: Option<SourceLoc>,
    ) -> MockOutcome;

    fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        Vec::new()
    }
}

/// A no-op runtime used for tests that don't exercise any GMod API.
pub struct NoopRuntime;

impl MockRuntime for NoopRuntime {
    fn invoke_global(
        &mut self,
        name: &str,
        _args: &[SymbolicValue],
        _loc: Option<SourceLoc>,
    ) -> MockOutcome {
        MockOutcome::Unknown(format!("api:{name}"))
    }

    fn invoke_method(
        &mut self,
        _receiver: &LuaValue,
        method: &str,
        _args: &[SymbolicValue],
        _loc: Option<SourceLoc>,
    ) -> MockOutcome {
        MockOutcome::Unknown(format!("method:{method}"))
    }
}

/// Helper: build a high-severity anomaly (the most common kind emitted by mock domains).
pub(crate) fn high_anomaly(
    kind: impl Into<String>,
    detail: impl Into<String>,
    fix: impl Into<String>,
    loc: Option<SourceLoc>,
) -> Anomaly {
    Anomaly {
        kind: kind.into(),
        severity: Severity::High,
        confidence: crate::report::Confidence::High,
        detail: detail.into(),
        fix: fix.into(),
        loc,
    }
}

#[allow(dead_code)]
fn _severity_doc(_: Severity) {}

/// The composite GMod mock runtime: owns all six domains (vgui + hook + timer + net +
/// GMGlobals + gamemode) and routes `invoke_global` / `invoke_method` to the right one.
pub struct GmodRuntime {
    pub vgui: vgui::VguiRuntime,
    pub hook: hook::HookDomain,
    pub timer: timer::TimerDomain,
    pub net: net::NetDomain,
    pub gm_globals: gm_globals::GmGlobalsDomain,
    pub gamemode: gamemode::GamemodeDomain,
}

impl GmodRuntime {
    pub fn new() -> Self {
        Self {
            vgui: vgui::VguiRuntime::new(),
            hook: hook::HookDomain::new(),
            timer: timer::TimerDomain::new(),
            net: net::NetDomain::new(),
            gm_globals: gm_globals::GmGlobalsDomain::new(),
            gamemode: gamemode::GamemodeDomain::new(),
        }
    }
}

impl Default for GmodRuntime {
    fn default() -> Self {
        Self::new()
    }
}

impl MockRuntime for GmodRuntime {
    fn invoke_global(
        &mut self,
        name: &str,
        args: &[SymbolicValue],
        loc: Option<SourceLoc>,
    ) -> MockOutcome {
        let file = loc_file(&loc);

        match name {
            "vgui.Create" | "vgui.Register" | "vgui.GetControlTable" => {
                self.vgui.invoke_global(name, args, loc)
            }
            "hook.Add" => {
                self.hook.add(args, &file, loc);
                MockOutcome::SideEffect
            }
            "hook.Run" | "hook.Call" => MockOutcome::SideEffect,
            "timer.Create" | "timer.Simple" => {
                let method = name.strip_prefix("timer.").unwrap_or("");
                self.timer.native_call(method, args, &file, loc);
                MockOutcome::SideEffect
            }
            "net.Start" => {
                self.net.start(args, loc);
                MockOutcome::SideEffect
            }
            "net.Receive" => {
                self.net.receive(args);
                MockOutcome::SideEffect
            }
            "util.AddNetworkString" => {
                self.net.add_network_string(args, &file, loc);
                MockOutcome::SideEffect
            }
            "SetGMBool" | "SetGMString" | "SetGMInt" | "SetGMEntity" | "SetGMFloat" => {
                self.gm_globals.set_global(args, loc);
                MockOutcome::SideEffect
            }
            "ReserveGlobal" => {
                self.gm_globals.reserve_global(args);
                MockOutcome::SideEffect
            }
            "InitGamemode" => {
                self.gamemode.init_gamemode();
                MockOutcome::SideEffect
            }
            _ => MockOutcome::Unknown(format!("api:{name}")),
        }
    }

    fn invoke_method(
        &mut self,
        receiver: &LuaValue,
        method: &str,
        args: &[SymbolicValue],
        loc: Option<SourceLoc>,
    ) -> MockOutcome {
        match method {
            "Timer" | "TimerSimple" => {
                if let Some(name) = args.first().and_then(|v| match v {
                    SymbolicValue::Concrete(LuaValue::String(s)) => Some(s.clone()),
                    _ => None,
                }) {
                    self.timer.gm.push(name);
                }
                let _ = loc;
                return MockOutcome::SideEffect;
            }
            "ReserveGlobal" => {
                self.gm_globals.reserve_global(args);
                return MockOutcome::SideEffect;
            }
            "HookGamemode" => {
                return MockOutcome::SideEffect;
            }
            _ => {}
        }
        self.vgui.invoke_method(receiver, method, args, loc)
    }

    fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        let mut all = Vec::new();
        all.extend(self.vgui.drain_anomalies());
        all.extend(self.hook.drain_anomalies());
        all.extend(self.timer.drain_anomalies());
        all.extend(self.net.drain_anomalies());
        all.extend(self.gm_globals.drain_anomalies());
        all.extend(self.gamemode.drain_anomalies());
        all
    }
}

fn loc_file(loc: &Option<SourceLoc>) -> String {
    loc.as_ref()
        .and_then(|l| l.0.first())
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string()
}
