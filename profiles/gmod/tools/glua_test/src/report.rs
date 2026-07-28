//! Component B1-5: Report Generator (双层 report).
//!
//! Design ref: design.md §"输出格式(决策5:预判 + 全 trace)" and §"Anomaly 类型 + severity".

use serde::{Deserialize, Serialize};

#[derive(Copy, Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    High,
    Medium,
    Unknown,
}

#[derive(Copy, Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Confidence {
    High,
    Medium,
    Low,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Anomaly {
    #[serde(rename = "type")]
    pub kind: String,
    pub severity: Severity,
    pub confidence: Confidence,
    pub detail: String,
    pub fix: String,
    pub loc: Option<SourceLoc>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(transparent)]
pub struct SourceLoc(pub Vec<serde_json::Value>);

impl SourceLoc {
    pub fn new(file: impl Into<String>, line: usize, col: usize) -> Self {
        Self(vec![
            serde_json::Value::String(file.into()),
            serde_json::Value::Number(line.into()),
            serde_json::Value::Number(col.into()),
        ])
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TraceNode {
    pub i: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub loc: Option<SourceLoc>,
    pub op: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<serde_json::Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BranchRecord {
    pub id: String,
    pub cond: String,
    pub explored: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Trace {
    pub entry: String,
    pub nodes: Vec<TraceNode>,
    pub branches: Vec<BranchRecord>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Report {
    pub engine: String,
    pub mock_version: String,
    pub files: Vec<String>,
    pub entry_points: Vec<String>,
    pub traces: Vec<Trace>,
    pub anomalies: Vec<Anomaly>,
    pub summary: Summary,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Summary {
    pub total_anomalies: usize,
    pub by_severity: BySeverity,
    pub coverage: Coverage,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct BySeverity {
    pub high: usize,
    pub medium: usize,
    pub unknown: usize,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Coverage {
    pub paths_explored: usize,
    pub unknown_apis: Vec<String>,
}

impl Report {
    pub fn empty(files: Vec<String>) -> Self {
        Self {
            engine: format!("glua_test/{}", env!("CARGO_PKG_VERSION")),
            mock_version: String::new(),
            files,
            entry_points: Vec::new(),
            traces: Vec::new(),
            anomalies: Vec::new(),
            summary: Summary {
                total_anomalies: 0,
                by_severity: BySeverity::default(),
                coverage: Coverage::default(),
            },
        }
    }

    pub fn finalize(&mut self) {
        let mut by = BySeverity::default();
        for a in &self.anomalies {
            match a.severity {
                Severity::High => by.high += 1,
                Severity::Medium => by.medium += 1,
                Severity::Unknown => by.unknown += 1,
            }
        }
        let paths_explored = self.traces.len();
        let mut seen = std::collections::BTreeSet::new();
        let mut unknown_apis = Vec::new();
        for t in &self.traces {
            for n in &t.nodes {
                if n.op == "unknown_api" {
                    if let Some(d) = &n.detail {
                        if let Some(api) = d.get("api").and_then(|v| v.as_str()) {
                            if seen.insert(api.to_string()) {
                                unknown_apis.push(api.to_string());
                            }
                        }
                    }
                }
            }
        }
        self.summary = Summary {
            total_anomalies: self.anomalies.len(),
            by_severity: by,
            coverage: Coverage {
                paths_explored,
                unknown_apis,
            },
        };
    }
}
