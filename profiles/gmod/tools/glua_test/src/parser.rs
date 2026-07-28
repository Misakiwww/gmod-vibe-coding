//! Component B1-2: Parser (full-moon) + realm inference + entry-point derivation.
//!
//! Design ref: design.md §"组件 1:Parser(full-moon)" and §"入口自动推导(决策9)".
//!
//! full-moon 2.x notes:
//!   - `full_moon::parse` parses Lua 5.1 by default (always-on baseline; 5.2+ need feature flags).
//!   - The AST is heterogeneously typed; traverse `Block::stmts()` and recurse into `Stmt`.
//!   - Several AST enums are #[non_exhaustive]; all matches carry a `_ =>` arm.

use std::path::Path;

use full_moon::ast::{Ast, Block, Call, Expression, FunctionArgs, FunctionCall, Index, Prefix, Stmt, Suffix};
use full_moon::node::Node;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Realm {
    Server,
    Client,
    Shared,
}

impl Realm {
    pub fn from_path(path: &Path) -> Self {
        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let stem = name.split('.').next().unwrap_or("");
        if stem.starts_with("sv_") {
            Realm::Server
        } else if stem.starts_with("cl_") {
            Realm::Client
        } else {
            Realm::Shared
        }
    }
}

#[derive(Clone)]
pub struct ParsedFile {
    pub path: String,
    pub realm: Realm,
    pub ast: Ast,
}

impl ParsedFile {
    pub fn block(&self) -> &Block {
        self.ast.nodes()
    }
}

pub fn parse_source(path: &str, source: &str) -> Result<ParsedFile, String> {
    let ast = full_moon::parse(source).map_err(|e| format!("parse error in {path}: {e:?}"))?;
    Ok(ParsedFile {
        path: path.to_string(),
        realm: Realm::from_path(Path::new(path)),
        ast,
    })
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum EntryPoint {
    Concommand(String),
    NetReceive(String),
    HookAdd { event: String, id: String },
    FileTopLevel,
}

impl EntryPoint {
    pub fn descriptor(&self) -> String {
        match self {
            EntryPoint::Concommand(n) => format!("concommand:{n}"),
            EntryPoint::NetReceive(n) => format!("net.Receive:{n}"),
            EntryPoint::HookAdd { event, id } => format!("hook.Add:{event}/{id}"),
            EntryPoint::FileTopLevel => "entry:file-top".to_string(),
        }
    }
}

pub fn derive_entry_points(file: &ParsedFile) -> Vec<EntryPoint> {
    let mut entries = vec![EntryPoint::FileTopLevel];
    scan_block_calls(file.block(), &mut |callee, args| {
        let path_strs: Vec<&str> = callee.iter().map(|s| s.as_str()).collect();
        match path_strs.as_slice() {
            ["concommand", "Add"] => {
                if let Some(name) = first_string_arg(&args) {
                    entries.push(EntryPoint::Concommand(name));
                }
            }
            ["net", "Receive"] => {
                if let Some(name) = first_string_arg(&args) {
                    entries.push(EntryPoint::NetReceive(name));
                }
            }
            ["hook", "Add"] => {
                let mut it = string_args(&args);
                if let (Some(event), Some(id)) = (it.next(), it.next()) {
                    entries.push(EntryPoint::HookAdd { event, id });
                }
            }
            _ => {}
        }
    });
    dedup_preserve_order(&mut entries);
    entries
}

pub fn node_loc(file: &str, node: &dyn Node) -> Option<(String, usize, usize)> {
    let (start, _end) = node.range()?;
    Some((file.to_string(), start.line(), start.character()))
}

/// A net-related call site found by static AST scanning (independent of execution).
/// Used so net_unpaired detection works even when net.Start/Receive live inside a
/// function body that FileTopLevel execution never reaches.
#[derive(Clone, Debug)]
pub struct NetCallSite {
    pub kind: NetCallKind,
    pub name: String,
    pub loc: Option<(String, usize, usize)>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NetCallKind {
    AddNetworkString,
    Start,
    Receive,
}

/// Recursively scan a file's AST for `util.AddNetworkString("x")` / `net.Start("x")` /
/// `net.Receive("x", fn)` call sites with string-literal first args. Unlike
/// derive_entry_points (top-level only), this descends into function bodies so net calls
/// nested inside callbacks are still seen for static pairing analysis.
pub fn scan_net_calls(file: &ParsedFile) -> Vec<NetCallSite> {
    let path = &file.path;
    let mut sites = Vec::new();
    let mut f = |callee: Vec<String>, args: Vec<Expression>, loc: Option<(String, usize, usize)>| {
        let strs: Vec<&str> = callee.iter().map(|s| s.as_str()).collect();
        let name = first_str_arg(&args);
        let (kind, has_name) = match strs.as_slice() {
            ["util", "AddNetworkString"] => (NetCallKind::AddNetworkString, true),
            ["net", "Start"] => (NetCallKind::Start, true),
            ["net", "Receive"] => (NetCallKind::Receive, true),
            _ => return,
        };
        let _ = has_name;
        if let Some(n) = name {
            sites.push(NetCallSite { kind, name: n, loc });
        }
    };
    scan_block_deep(file.block(), path, &mut f);
    sites
}

/// Deep recursive walk: like scan_block_calls but also descends into FunctionDeclaration /
/// LocalFunction / anonymous-function bodies, so net calls inside callbacks are found.
fn scan_block_deep<F>(block: &Block, file: &str, f: &mut F)
where
    F: FnMut(Vec<String>, Vec<Expression>, Option<(String, usize, usize)>),
{
    for stmt in block.stmts() {
        walk_stmt_deep(stmt, file, f);
    }
}

fn walk_stmt_deep<F>(stmt: &Stmt, file: &str, f: &mut F)
where
    F: FnMut(Vec<String>, Vec<Expression>, Option<(String, usize, usize)>),
{
    match stmt {
        Stmt::FunctionCall(call) => {
            if let Some((callee, args)) = resolve_dotted_call(call) {
                let loc = node_loc(file, call);
                f(callee, args, loc);
            }
        }
        Stmt::If(if_stmt) => {
            scan_block_deep(if_stmt.block(), file, f);
            if let Some(else_ifs) = if_stmt.else_if() {
                for ei in else_ifs {
                    scan_block_deep(ei.block(), file, f);
                }
            }
            if let Some(else_b) = if_stmt.else_block() {
                scan_block_deep(else_b, file, f);
            }
        }
        Stmt::While(w) => scan_block_deep(w.block(), file, f),
        Stmt::Repeat(r) => scan_block_deep(r.block(), file, f),
        Stmt::Do(d) => scan_block_deep(d.block(), file, f),
        Stmt::NumericFor(nf) => scan_block_deep(nf.block(), file, f),
        Stmt::GenericFor(gf) => scan_block_deep(gf.block(), file, f),
        // Descend into function bodies — this is the key difference vs walk_stmt.
        Stmt::FunctionDeclaration(fd) => scan_block_deep(fd.body().block(), file, f),
        Stmt::LocalFunction(lf) => scan_block_deep(lf.body().block(), file, f),
        _ => {}
    }
}

fn first_str_arg(args: &[Expression]) -> Option<String> {
    args.iter().find_map(|e| match e {
        Expression::String(tok) => Some(unquote_string(&tok.token().to_string())),
        _ => None,
    })
}


fn scan_block_calls<F: FnMut(Vec<String>, Vec<Expression>)>(block: &Block, f: &mut F) {
    for stmt in block.stmts() {
        walk_stmt(stmt, f);
    }
}

fn walk_stmt<F: FnMut(Vec<String>, Vec<Expression>)>(stmt: &Stmt, f: &mut F) {
    match stmt {
        Stmt::FunctionCall(call) => {
            if let Some((callee, args)) = resolve_dotted_call(call) {
                f(callee, args);
            }
        }
        Stmt::If(if_stmt) => {
            scan_block_calls(if_stmt.block(), f);
            if let Some(else_ifs) = if_stmt.else_if() {
                for else_if in else_ifs {
                    scan_block_calls(else_if.block(), f);
                }
            }
            if let Some(else_block) = if_stmt.else_block() {
                scan_block_calls(else_block, f);
            }
        }
        Stmt::While(while_stmt) => scan_block_calls(while_stmt.block(), f),
        Stmt::Repeat(repeat_stmt) => scan_block_calls(repeat_stmt.block(), f),
        Stmt::Do(do_stmt) => scan_block_calls(do_stmt.block(), f),
        Stmt::NumericFor(for_stmt) => scan_block_calls(for_stmt.block(), f),
        Stmt::GenericFor(for_stmt) => scan_block_calls(for_stmt.block(), f),
        _ => {}
    }
}

fn resolve_dotted_call(call: &FunctionCall) -> Option<(Vec<String>, Vec<Expression>)> {
    let mut path = Vec::new();
    match call.prefix() {
        Prefix::Name(name) => path.push(name.token().to_string()),
        Prefix::Expression(_) => return None,
        _ => return None,
    }
    let mut trailing_args: Vec<Expression> = Vec::new();
    let mut found_call = false;
    for suffix in call.suffixes() {
        match suffix {
            Suffix::Index(Index::Dot { name, .. }) => {
                path.push(name.token().to_string());
            }
            Suffix::Index(Index::Brackets { .. }) => return None,
            Suffix::Call(Call::AnonymousCall(args)) => {
                trailing_args = collect_args(args);
                found_call = true;
            }
            Suffix::Call(Call::MethodCall(_)) => return None,
            _ => return None,
        }
    }
    if !found_call || path.len() < 2 {
        return None;
    }
    Some((path, trailing_args))
}

fn collect_args(args: &FunctionArgs) -> Vec<Expression> {
    match args {
        FunctionArgs::Parentheses { arguments, .. } => arguments.iter().cloned().collect(),
        FunctionArgs::String(tok) => vec![Expression::String(tok.clone())],
        FunctionArgs::TableConstructor(tc) => vec![Expression::TableConstructor(tc.clone())],
        _ => Vec::new(),
    }
}

fn first_string_arg(args: &[Expression]) -> Option<String> {
    string_args(args).next()
}

fn string_args(args: &[Expression]) -> impl Iterator<Item = String> + '_ {
    args.iter().filter_map(|e| match e {
        Expression::String(tok) => Some(unquote_string(&tok.token().to_string())),
        _ => None,
    })
}

fn unquote_string(raw: &str) -> String {
    let bytes = raw.as_bytes();
    if bytes.len() >= 2 {
        let first = bytes[0];
        let last = bytes[bytes.len() - 1];
        if (first == b'"' && last == b'"') || (first == b'\'' && last == b'\'') {
            return raw[1..raw.len() - 1].to_string();
        }
        if raw.starts_with("[[") && raw.ends_with("]]") {
            return raw[2..raw.len() - 2].to_string();
        }
    }
    raw.to_string()
}

fn dedup_preserve_order<T: PartialEq + Eq + std::hash::Hash + Clone>(v: &mut Vec<T>) {
    let mut seen = std::collections::HashSet::new();
    v.retain(|e| seen.insert(e.clone()));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn realm_inference() {
        assert_eq!(Realm::from_path(Path::new("sv_init.lua")), Realm::Server);
        assert_eq!(Realm::from_path(Path::new("cl_render.lua")), Realm::Client);
        assert_eq!(Realm::from_path(Path::new("sh_config.lua")), Realm::Shared);
        assert_eq!(Realm::from_path(Path::new("init.lua")), Realm::Shared);
    }

    #[test]
    fn parse_simple() {
        let src = "local x = 1\nif x > 0 then\n    print(\"yes\")\nend\n";
        let parsed = parse_source("cl_test.lua", src).expect("parse");
        assert_eq!(parsed.realm, Realm::Client);
    }

    #[test]
    fn entry_points_file_toplevel_always_present() {
        let parsed = parse_source("sh_x.lua", "local a = 1").unwrap();
        let entries = derive_entry_points(&parsed);
        assert!(entries.iter().any(|e| matches!(e, EntryPoint::FileTopLevel)));
    }

    #[test]
    fn entry_points_derive_concommand_net_hook() {
        let src = r#"
concommand.Add("jbtm_menu", function() end)
net.Receive("JBTM_SaveConfig", function() end)
hook.Add("OnRoundStart", "JBTM_Reset", function() end)
"#;
        let parsed = parse_source("sv_init.lua", src).unwrap();
        let entries = derive_entry_points(&parsed);
        assert!(entries.contains(&EntryPoint::Concommand("jbtm_menu".into())));
        assert!(entries.contains(&EntryPoint::NetReceive("JBTM_SaveConfig".into())));
        assert!(entries.contains(&EntryPoint::HookAdd {
            event: "OnRoundStart".into(),
            id: "JBTM_Reset".into()
        }));
    }

    #[test]
    fn entry_points_ignores_non_string_args() {
        let src = "hook.Add(someEvent, \"id\", function() end)\n";
        let parsed = parse_source("cl_x.lua", src).unwrap();
        let entries = derive_entry_points(&parsed);
        assert!(!entries.iter().any(|e| matches!(e, EntryPoint::HookAdd { .. })));
    }
}
