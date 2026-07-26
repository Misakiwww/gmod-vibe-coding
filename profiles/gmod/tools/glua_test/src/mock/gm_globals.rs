//! B4-4 GMGlobals domain: ReserveGlobal/ClearGlobals + unreserved_global_cleared detection.
//!
//! Design ref: design.md §"Mock Runtime 架构" (GMGlobals row) + gmod-guardrails.md G2#3.
//!
//! G2#3 trap: a new GMGlobals key (SetGMBool/String/Int/Entity) never registered with
//! `ReserveGlobal` gets wiped by `ClearGlobals` at round start.

use std::collections::{HashMap, HashSet};

use crate::mock::high_anomaly;
use crate::report::{Anomaly, SourceLoc};
use crate::value::SymbolicValue;

pub struct GmGlobalsDomain {
    pub reserved: HashSet<String>,
    pub set_keys: HashMap<String, Option<SourceLoc>>,
    anomalies: Vec<Anomaly>,
}

impl GmGlobalsDomain {
    pub fn new() -> Self {
        Self {
            reserved: HashSet::new(),
            set_keys: HashMap::new(),
            anomalies: Vec::new(),
        }
    }

    pub fn reserve_global(&mut self, args: &[SymbolicValue]) {
        if let Some(name) = string_arg(args.first()) {
            self.reserved.insert(name);
        }
    }

    pub fn set_global(&mut self, args: &[SymbolicValue], loc: Option<SourceLoc>) {
        if let Some(name) = string_arg(args.first()) {
            self.set_keys.entry(name).or_insert(loc);
        }
    }

    pub fn analyze_unreserved(&mut self) {
        let set: Vec<(String, Option<SourceLoc>)> = self
            .set_keys
            .iter()
            .map(|(k, l)| (k.clone(), l.clone()))
            .collect();
        for (name, loc) in set {
            if !self.reserved.contains(&name) {
                self.anomalies.push(high_anomaly(
                    "unreserved_global_cleared",
                    format!(
                        "SetGM*(\"{name}\") without ReserveGlobal(\"{name}\"): the value is wiped by \
                         ClearGlobals at round start, so it won't survive into the next round"
                    ),
                    "call ReserveGlobal(\"name\") at file load time, before any SetGM* for that key",
                    loc,
                ));
            }
        }
    }

    pub fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        self.analyze_unreserved();
        std::mem::take(&mut self.anomalies)
    }
}

impl Default for GmGlobalsDomain {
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
