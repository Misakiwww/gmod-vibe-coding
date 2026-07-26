//! B4-5 gamemode lifecycle domain: GM (load-time) vs GAMEMODE (runtime) + runtime_gm_nil.
//!
//! Design ref: design.md §"Mock Runtime 架构" (gamemode row) + gmod-guardrails.md G2#9.
//!
//! G2#9 trap: the global `GM` table is only valid during gamemode file loading; after
//! InitGamemode runs, `GM` is nil and the live table is `GAMEMODE`.

use crate::mock::high_anomaly;
use crate::report::{Anomaly, SourceLoc};

use super::hook::is_gamemode_file;

pub struct GamemodeDomain {
    pub phase: GamemodePhase,
    anomalies: Vec<Anomaly>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GamemodePhase {
    Load,
    Runtime,
}

impl GamemodeDomain {
    pub fn new() -> Self {
        Self {
            phase: GamemodePhase::Load,
            anomalies: Vec::new(),
        }
    }

    pub fn init_gamemode(&mut self) {
        self.phase = GamemodePhase::Runtime;
    }

    pub fn flag_runtime_gm_use(&mut self, loc: Option<SourceLoc>, file: &str, detail: &str) {
        if is_gamemode_file(file) {
            self.anomalies.push(high_anomaly(
                "runtime_gm_nil",
                format!(
                    "bare global `GM` used at runtime: {detail}. `GM` is only valid during gamemode \
                     file loading; after InitGamemode it is nil and the live table is `GAMEMODE`"
                ),
                "use `GAMEMODE` (not `GM`) for any access that runs after file load",
                loc,
            ));
        }
    }

    pub fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        std::mem::take(&mut self.anomalies)
    }
}

impl Default for GamemodeDomain {
    fn default() -> Self {
        Self::new()
    }
}
