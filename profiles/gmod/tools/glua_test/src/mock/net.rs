//! B4-3 net domain: AddNetworkString + Start/Receive pairing + net_unpaired / net_realm_violation.
//!
//! Design ref: design.md §"Mock Runtime 架构" (net row) + gmod-guardrails.md G2#8 + decision 4.

use std::collections::HashSet;

use crate::mock::high_anomaly;
use crate::report::{Anomaly, SourceLoc};
use crate::value::SymbolicValue;

pub struct NetDomain {
    pub strings: HashSet<String>,
    pub started: Vec<(String, Option<SourceLoc>)>,
    pub receivers: HashSet<String>,
    pub addns_locs: Vec<(String, Option<SourceLoc>)>,
    anomalies: Vec<Anomaly>,
}

impl NetDomain {
    pub fn new() -> Self {
        Self {
            strings: HashSet::new(),
            started: Vec::new(),
            receivers: HashSet::new(),
            addns_locs: Vec::new(),
            anomalies: Vec::new(),
        }
    }

    pub fn add_network_string(&mut self, args: &[SymbolicValue], file: &str, loc: Option<SourceLoc>) {
        let name = string_arg(args.first()).unwrap_or_default();
        self.strings.insert(name.clone());
        self.addns_locs.push((name.clone(), loc.clone()));
        if is_client_file(file) {
            self.anomalies.push(high_anomaly(
                "net_realm_violation",
                format!(
                    "util.AddNetworkString(\"{name}\") called from a client file (cl_): \
                     AddNetworkString is server-only and will error at runtime"
                ),
                "move the AddNetworkString call to a server file (sv_ / sh_ guarded by SERVER)",
                loc,
            ));
        }
    }

    pub fn start(&mut self, args: &[SymbolicValue], loc: Option<SourceLoc>) {
        let name = string_arg(args.first()).unwrap_or_default();
        self.started.push((name, loc));
    }

    pub fn receive(&mut self, args: &[SymbolicValue]) {
        let name = string_arg(args.first()).unwrap_or_default();
        self.receivers.insert(name);
    }

    pub fn analyze_pairing(&mut self) {
        let started: Vec<(String, Option<SourceLoc>)> = self.started.clone();
        for (name, loc) in started {
            let has_receiver = self.receivers.contains(&name);
            let has_string = self.strings.contains(&name);
            if !has_receiver && !has_string {
                self.anomalies.push(high_anomaly(
                    "net_unpaired",
                    format!(
                        "net.Start(\"{name}\") has no matching net.Receive and was never registered \
                         with util.AddNetworkString — the message is never sent/received"
                    ),
                    "add util.AddNetworkString(\"name\") (server) and net.Receive(\"name\", fn) on the other realm",
                    loc,
                ));
            }
        }
    }

    pub fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        self.analyze_pairing();
        std::mem::take(&mut self.anomalies)
    }
}

impl Default for NetDomain {
    fn default() -> Self {
        Self::new()
    }
}

fn is_client_file(file: &str) -> bool {
    let norm = file.replace('\\', "/");
    let name = norm.rsplit('/').next().unwrap_or("");
    let stem = name.split('.').next().unwrap_or("");
    stem.starts_with("cl_")
}

fn string_arg(v: Option<&SymbolicValue>) -> Option<String> {
    match v? {
        SymbolicValue::Concrete(crate::value::LuaValue::String(s)) => Some(s.clone()),
        _ => None,
    }
}
