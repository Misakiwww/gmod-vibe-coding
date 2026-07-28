//! Component B1-4/B2/B3: AST tree-walking Executor + ExecutionState + closures + metatables.
//!
//! Design ref: design.md §"组件 2:Executor(AST 树遍历符号执行器)— 核心".
//!
//! Tree-walking interpreter over the full-moon AST using persistent (structurally-shared)
//! state so DFS path forks are cheap. Supports: local/global assignment, if/elseif/else,
//! while/repeat/numeric-for/generic-for(pairs/ipairs), function calls (user closures +
//! natives + mock runtime), closures with upvalue capture, OOP method syntax, return/break,
//! binary/unary operators, table constructors, and metatable-aware field read/write.

use std::cell::RefCell;
use std::rc::Rc;

use full_moon::ast::{
    self, Block, Call, Expression, FunctionArgs, FunctionCall, Index, Prefix, Stmt, Suffix, UnOp,
    Var,
};
use im_rc::{HashMap as ImHashMap, Vector as ImVector};

use crate::mock::{MockOutcome, MockRuntime};
use crate::parser::{node_loc, EntryPoint};
use crate::report::{BranchRecord, SourceLoc, Trace, TraceNode};
use crate::value::{self, LuaFunction, LuaTable, LuaValue, SymbolicValue};

#[derive(Clone, Copy, Debug)]
pub struct Limits {
    pub max_paths: usize,
    pub max_depth: usize,
    pub max_loop_iters: usize,
    pub max_ticks: usize,
}

impl Default for Limits {
    fn default() -> Self {
        Self {
            max_paths: 100,
            max_depth: 20,
            max_loop_iters: 10,
            max_ticks: 100_000,
        }
    }
}

#[derive(Clone)]
pub struct ExecutionState {
    pub locals: ImHashMap<String, SymbolicValue>,
    pub globals: ImHashMap<String, SymbolicValue>,
    pub path_conditions: ImVector<String>,
    pub trace: Vec<TraceNode>,
    pub depth: usize,
    pub ticks: usize,
    pub returned: bool,
    pub return_value: SymbolicValue,
}

impl ExecutionState {
    pub fn new() -> Self {
        Self {
            locals: ImHashMap::new(),
            globals: ImHashMap::new(),
            path_conditions: ImVector::new(),
            trace: Vec::new(),
            depth: 0,
            ticks: 0,
            returned: false,
            return_value: SymbolicValue::nil(),
        }
    }

    pub fn lookup(&self, name: &str) -> SymbolicValue {
        if let Some(v) = self.locals.get(name) {
            return v.clone();
        }
        if let Some(v) = self.globals.get(name) {
            return v.clone();
        }
        SymbolicValue::nil()
    }

    fn push_node(&mut self, op: &str, detail: Option<serde_json::Value>) {
        let i = self.trace.len();
        self.trace.push(TraceNode {
            i,
            loc: None,
            op: op.to_string(),
            detail,
        });
    }

    fn push_node_loc(
        &mut self,
        op: &str,
        file: &str,
        node: &dyn full_moon::node::Node,
        detail: Option<serde_json::Value>,
    ) {
        let i = self.trace.len();
        let loc = node_loc(file, node).map(|(f, l, c)| SourceLoc::new(f, l, c));
        self.trace.push(TraceNode { i, loc, op: op.to_string(), detail });
    }

    fn tick(&mut self, limits: Limits) -> Result<(), String> {
        self.ticks += 1;
        if self.ticks > limits.max_ticks {
            return Err("tick budget exhausted (max_ticks)".into());
        }
        Ok(())
    }
}

impl Default for ExecutionState {
    fn default() -> Self {
        Self::new()
    }
}

pub struct PathResult {
    pub trace: Trace,
    pub branches: Vec<BranchRecord>,
}

pub fn execute_file(
    file: &crate::parser::ParsedFile,
    entry: &EntryPoint,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<PathResult, String> {
    let mut state = ExecutionState::new();
    let file_path = file.path.clone();
    install_native_globals(&mut state);

    match entry {
        EntryPoint::FileTopLevel => {
            exec_block(file.ast.nodes(), &file_path, &mut state, limits, runtime)?;
        }
        EntryPoint::Concommand(_)
        | EntryPoint::NetReceive(_)
        | EntryPoint::HookAdd { .. } => {
            state.push_node(
                "entry_deferred",
                Some(serde_json::json!({ "entry": entry.descriptor() })),
            );
        }
    }

    let trace = Trace {
        entry: entry.descriptor(),
        nodes: std::mem::take(&mut state.trace),
        branches: Vec::new(),
    };
    Ok(PathResult {
        trace,
        branches: Vec::new(),
    })
}

fn exec_block(
    block: &Block,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<(), String> {
    for stmt in block.stmts() {
        state.tick(limits)?;
        exec_stmt(stmt, file, state, limits, runtime)?;
        if state.returned {
            return Ok(());
        }
    }
    if let Some(last) = block.last_stmt() {
        state.tick(limits)?;
        exec_last_stmt(last, file, state, limits, runtime)?;
    }
    Ok(())
}

fn exec_stmt(
    stmt: &Stmt,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<(), String> {
    match stmt {
        Stmt::LocalAssignment(local) => {
            let names: Vec<String> = local.names().iter().map(|t| t.token().to_string()).collect();
            let exprs: Vec<Expression> = local.expressions().iter().cloned().collect();
            for (i, name) in names.iter().enumerate() {
                let val = if i < exprs.len() {
                    eval_expr(&exprs[i], file, state, limits, runtime)?
                } else {
                    SymbolicValue::nil()
                };
                state.locals.insert(name.clone(), val.clone());
                state.push_node_loc(
                    "assign_local",
                    file,
                    local,
                    Some(serde_json::json!({ "name": name, "val": describe(&val) })),
                );
            }
        }
        Stmt::Assignment(assign) => {
            let targets: Vec<Var> = assign.variables().iter().cloned().collect();
            let exprs: Vec<Expression> = assign.expressions().iter().cloned().collect();
            for (i, target) in targets.iter().enumerate() {
                let val = if i < exprs.len() {
                    eval_expr(&exprs[i], file, state, limits, runtime)?
                } else {
                    SymbolicValue::nil()
                };
                match target {
                    Var::Name(tok) => {
                        let name = tok.token().to_string();
                        if state.locals.contains_key(&name) {
                            state.locals.insert(name.clone(), val.clone());
                            state.push_node_loc(
                                "assign_local",
                                file,
                                assign,
                                Some(serde_json::json!({ "name": name, "val": describe(&val) })),
                            );
                        } else {
                            state.globals.insert(name.clone(), val.clone());
                            state.push_node_loc(
                                "assign_global",
                                file,
                                assign,
                                Some(serde_json::json!({ "name": name, "val": describe(&val) })),
                            );
                        }
                    }
                    Var::Expression(varexpr) => {
                        assign_field(varexpr, val.clone(), file, state, limits, runtime)?;
                    }
                    _ => {
                        state.push_node("assign_target_unhandled", None);
                    }
                }
            }
        }
        Stmt::If(if_stmt) => {
            let cond = eval_expr(if_stmt.condition(), file, state, limits, runtime)?;
            state.push_node_loc(
                "branch",
                file,
                if_stmt,
                Some(serde_json::json!({
                    "cond": describe(&cond),
                    "taken": cond.is_truthy()
                })),
            );
            if cond.is_truthy() {
                exec_block(if_stmt.block(), file, state, limits, runtime)?;
            } else {
                let mut executed = false;
                if let Some(else_ifs) = if_stmt.else_if() {
                    for else_if in else_ifs {
                        let eicond = eval_expr(else_if.condition(), file, state, limits, runtime)?;
                        if eicond.is_truthy() {
                            exec_block(else_if.block(), file, state, limits, runtime)?;
                            executed = true;
                            break;
                        }
                    }
                }
                if !executed {
                    if let Some(else_block) = if_stmt.else_block() {
                        exec_block(else_block, file, state, limits, runtime)?;
                    }
                }
            }
        }
        Stmt::While(while_stmt) => {
            let mut iters = 0;
            loop {
                if iters >= limits.max_loop_iters {
                    state.push_node(
                        "loop_budget",
                        Some(serde_json::json!({ "kind": "while", "max_iters": limits.max_loop_iters })),
                    );
                    break;
                }
                let cond = eval_expr(while_stmt.condition(), file, state, limits, runtime)?;
                if !cond.is_truthy() {
                    break;
                }
                exec_block(while_stmt.block(), file, state, limits, runtime)?;
                if state.returned {
                    break;
                }
                iters += 1;
                state.tick(limits)?;
            }
        }
        Stmt::Repeat(repeat_stmt) => {
            let mut iters = 0;
            loop {
                if iters >= limits.max_loop_iters {
                    state.push_node(
                        "loop_budget",
                        Some(serde_json::json!({ "kind": "repeat", "max_iters": limits.max_loop_iters })),
                    );
                    break;
                }
                exec_block(repeat_stmt.block(), file, state, limits, runtime)?;
                if state.returned {
                    break;
                }
                let cond = eval_expr(repeat_stmt.until(), file, state, limits, runtime)?;
                if cond.is_truthy() {
                    break;
                }
                iters += 1;
                state.tick(limits)?;
            }
        }
        Stmt::NumericFor(for_stmt) => {
            let start = eval_expr(for_stmt.start(), file, state, limits, runtime)?;
            let end = eval_expr(for_stmt.end(), file, state, limits, runtime)?;
            let (s, e) = match (&start, &end) {
                (SymbolicValue::Concrete(LuaValue::Number(a)), SymbolicValue::Concrete(LuaValue::Number(b))) => {
                    (*a, *b)
                }
                _ => {
                    state.push_node(
                        "for_symbolic",
                        Some(serde_json::json!({ "note": "non-concrete numeric for range; skipped" })),
                    );
                    return Ok(());
                }
            };
            let step_expr = for_stmt.step();
            let step = match step_expr {
                Some(expr) => match eval_expr(expr, file, state, limits, runtime)? {
                    SymbolicValue::Concrete(LuaValue::Number(n)) => n,
                    _ => 1.0,
                },
                None => 1.0,
            };
            let var_name = for_stmt.index_variable().token().to_string();
            let mut iters = 0;
            let mut i = s;
            while (step > 0.0 && i <= e) || (step < 0.0 && i >= e) {
                if iters >= limits.max_loop_iters {
                    state.push_node(
                        "loop_budget",
                        Some(serde_json::json!({ "kind": "numeric_for", "max_iters": limits.max_loop_iters })),
                    );
                    break;
                }
                state.locals.insert(var_name.clone(), SymbolicValue::from_number(i));
                exec_block(for_stmt.block(), file, state, limits, runtime)?;
                if state.returned {
                    break;
                }
                i += step;
                iters += 1;
                state.tick(limits)?;
            }
        }
        Stmt::GenericFor(for_stmt) => {
            let names: Vec<String> = for_stmt.names().iter().map(|t| t.token().to_string()).collect();
            let exprs: Vec<Expression> = for_stmt.expressions().iter().cloned().collect();
            let iter = classify_iterator(&exprs, file, state, limits, runtime)?;
            match iter {
                IteratorKind::Pairs(table_val) => {
                    if let SymbolicValue::Concrete(LuaValue::Table(t)) = table_val {
                        let entries = collect_table_entries(&t.borrow(), false);
                        run_for_entries(&entries, &names, for_stmt.block(), file, state, limits, runtime)?;
                    } else {
                        state.push_node(
                            "generic_for_non_table",
                            Some(serde_json::json!({ "note": "pairs() on a non-table value" })),
                        );
                    }
                }
                IteratorKind::Ipairs(table_val) => {
                    if let SymbolicValue::Concrete(LuaValue::Table(t)) = table_val {
                        let entries = collect_table_entries(&t.borrow(), true);
                        run_for_entries(&entries, &names, for_stmt.block(), file, state, limits, runtime)?;
                    }
                }
                IteratorKind::Other => {
                    state.push_node(
                        "generic_for_iterator_deferred",
                        Some(serde_json::json!({ "note": "non-pairs/ipairs iterator protocol not implemented" })),
                    );
                }
            }
        }
        Stmt::Do(do_stmt) => {
            exec_block(do_stmt.block(), file, state, limits, runtime)?;
        }
        Stmt::FunctionCall(call) => {
            let _ = eval_function_call(call, file, state, limits, runtime)?;
        }
        Stmt::FunctionDeclaration(fd) => {
            let body = fd.body();
            let func = make_function_value(func_display_name(fd), body, state);
            let fname = fd.name();
            if let Some(method_name) = fname.method_name() {
                let method_key = method_name.token().to_string();
                let names: Vec<String> = fname.names().iter().map(|t| t.token().to_string()).collect();
                bind_method_on_path(&names, &method_key, func.clone(), state, file, fd);
            } else {
                let names: Vec<String> = fname.names().iter().map(|t| t.token().to_string()).collect();
                if names.len() == 1 {
                    state.globals.insert(names[0].clone(), func.clone());
                } else {
                    set_field_on_path(&names, func.clone(), state);
                }
            }
            state.push_node_loc(
                "func_decl",
                file,
                fd,
                Some(serde_json::json!({ "name": func_display_name(fd) })),
            );
        }
        Stmt::LocalFunction(lf) => {
            let body = lf.body();
            let func = make_function_value(lf.name().token().to_string(), body, state);
            let name = lf.name().token().to_string();
            state.locals.insert(name.clone(), func.clone());
            state.push_node_loc(
                "func_decl",
                file,
                lf,
                Some(serde_json::json!({ "name": name, "local": true })),
            );
        }
        _ => {
            state.push_node("stmt_unhandled", None);
        }
    }
    Ok(())
}

fn eval_expr(
    expr: &Expression,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    state.tick(limits)?;
    match expr {
        Expression::Number(tok) => {
            let s = tok.token().to_string();
            Ok(SymbolicValue::from_number(parse_number(&s)))
        }
        Expression::String(tok) => Ok(SymbolicValue::from_string(unquote(&tok.token().to_string()))),
        Expression::Symbol(tok) => {
            let s = tok.token().to_string();
            match s.as_str() {
                "true" => Ok(SymbolicValue::from_bool(true)),
                "false" => Ok(SymbolicValue::from_bool(false)),
                "nil" => Ok(SymbolicValue::nil()),
                _ => Ok(SymbolicValue::Unknown(format!("symbol:{s}"))),
            }
        }
        Expression::Var(var) => eval_var(var, file, state, limits, runtime),
        Expression::FunctionCall(call) => eval_function_call(call, file, state, limits, runtime),
        Expression::BinaryOperator { lhs, binop, rhs } => {
            let l = eval_expr(lhs, file, state, limits, runtime)?;
            let r = eval_expr(rhs, file, state, limits, runtime)?;
            Ok(eval_binop(&l, binop, &r))
        }
        Expression::UnaryOperator { unop, expression } => {
            let v = eval_expr(expression, file, state, limits, runtime)?;
            Ok(eval_unop(unop, &v))
        }
        Expression::Parentheses { expression, .. } => eval_expr(expression, file, state, limits, runtime),
        Expression::TableConstructor(tc) => {
            let table = Rc::new(RefCell::new(LuaTable::new()));
            for field in tc.fields() {
                match field {
                    ast::Field::NameKey { key, value, .. } => {
                        let k = LuaValue::String(key.token().to_string());
                        let v = eval_expr(value, file, state, limits, runtime)?;
                        table.borrow_mut().set_direct(k, v);
                    }
                    ast::Field::ExpressionKey { key, value, .. } => {
                        let k = symbolic_to_lua(&eval_expr(key, file, state, limits, runtime)?);
                        let v = eval_expr(value, file, state, limits, runtime)?;
                        table.borrow_mut().set_direct(k, v);
                    }
                    ast::Field::NoKey(value) => {
                        let v = eval_expr(value, file, state, limits, runtime)?;
                        table.borrow_mut().array.push_back(v);
                    }
                    _ => {}
                }
            }
            Ok(SymbolicValue::Concrete(LuaValue::Table(table)))
        }
        Expression::Function(af) => {
            let body = af.body();
            Ok(make_function_value("<anonymous>".to_string(), body, state))
        }
        _ => Ok(SymbolicValue::Unknown(format!("expr:{}", expr_short(expr)))),
    }
}

fn eval_var(
    var: &Var,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    match var {
        Var::Name(tok) => {
            let name = tok.token().to_string();
            Ok(state.lookup(&name))
        }
        Var::Expression(varexpr) => {
            eval_var_expression(varexpr, file, state, limits, runtime)
        }
        _ => Ok(SymbolicValue::Unknown("var".into())),
    }
}

fn eval_var_expression(
    varexpr: &full_moon::ast::VarExpression,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    let mut current = eval_prefix(varexpr.prefix(), file, state, limits, runtime)?;
    for suffix in varexpr.suffixes() {
        match suffix {
            Suffix::Index(idx) => {
                let key = index_key(idx, file, state, limits, runtime)?;
                current = index_metatable(&current, &key);
            }
            Suffix::Call(call) => {
                let _ = call;
                return Ok(SymbolicValue::Unknown("chained_call".into()));
            }
            _ => {}
        }
    }
    Ok(current)
}

fn index_metatable(receiver: &SymbolicValue, key: &LuaValue) -> SymbolicValue {
    if let SymbolicValue::Concrete(LuaValue::Table(t)) = receiver {
        match t.borrow().index(key) {
            value::IndexResult::Found(v) => return v,
            value::IndexResult::NeedsMetaCall(_) => {
                return SymbolicValue::Unknown("__index_metafunc".into());
            }
        }
    }
    SymbolicValue::nil()
}

fn eval_prefix(
    prefix: &Prefix,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    match prefix {
        Prefix::Name(tok) => Ok(state.lookup(&tok.token().to_string())),
        Prefix::Expression(expr) => eval_expr(expr, file, state, limits, runtime),
        _ => Ok(SymbolicValue::Unknown("prefix".into())),
    }
}

fn index_key(
    idx: &Index,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<LuaValue, String> {
    match idx {
        Index::Dot { name, .. } => Ok(LuaValue::String(name.token().to_string())),
        Index::Brackets { expression, .. } => {
            let v = eval_expr(expression, file, state, limits, runtime)?;
            Ok(symbolic_to_lua(&v))
        }
        _ => Ok(LuaValue::Nil),
    }
}

fn eval_function_call(
    call: &FunctionCall,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    let mut path: Vec<String> = Vec::new();
    match call.prefix() {
        Prefix::Name(tok) => path.push(tok.token().to_string()),
        Prefix::Expression(_) => {
            state.push_node_loc("call_complex", file, call, None);
            return Ok(SymbolicValue::Unknown("call_complex".into()));
        }
        _ => {
            state.push_node_loc("call_complex", file, call, None);
            return Ok(SymbolicValue::Unknown("call_prefix".into()));
        }
    }
    let mut args_exprs: Vec<Expression> = Vec::new();
    let mut method: Option<String> = None;
    for suffix in call.suffixes() {
        match suffix {
            Suffix::Index(Index::Dot { name, .. }) => path.push(name.token().to_string()),
            Suffix::Index(Index::Brackets { .. }) => {
                state.push_node_loc("call_bracket_index", file, call, None);
                return Ok(SymbolicValue::Unknown("call_bracket".into()));
            }
            Suffix::Call(Call::AnonymousCall(fargs)) => {
                args_exprs = collect_args(fargs);
            }
            Suffix::Call(Call::MethodCall(mc)) => {
                method = Some(mc.name().token().to_string());
                args_exprs = collect_args(mc.args());
            }
            _ => {}
        }
    }

    let mut args: Vec<SymbolicValue> = Vec::with_capacity(args_exprs.len());
    for a in &args_exprs {
        args.push(eval_expr(a, file, state, limits, runtime)?);
    }

    let loc = node_loc(file, call).map(|(f, l, c)| SourceLoc::new(f, l, c));

    let callee_desc = if let Some(ref m) = method {
        format!("{}:{}", path.join("."), m)
    } else {
        path.join(".")
    };

    let direct: Option<Result<SymbolicValue, String>> = if let Some(ref m) = method {
        let receiver_val = resolve_receiver(&path, state);
        if let SymbolicValue::Concrete(LuaValue::Table(t)) = &receiver_val {
            let key = LuaValue::String(m.clone());
            match t.borrow().index(&key) {
                value::IndexResult::Found(SymbolicValue::Concrete(LuaValue::Function(_))) => {
                    let f = match t.borrow().index(&key) {
                        value::IndexResult::Found(SymbolicValue::Concrete(LuaValue::Function(f))) => {
                            symbolic_to_lua(&SymbolicValue::Concrete(LuaValue::Function(f)))
                        }
                        _ => LuaValue::Nil,
                    };
                    Some(call_function(&f, &args, Some(receiver_val.clone()), file, state, limits, runtime))
                }
                _ => None,
            }
        } else {
            None
        }
    } else {
        let callee_val = resolve_callable(&path, state);
        match callee_val {
            Some(SymbolicValue::Concrete(LuaValue::Function(_))) => {
                let f = match resolve_callable(&path, state) {
                    Some(SymbolicValue::Concrete(LuaValue::Function(f))) => symbolic_to_lua(
                        &SymbolicValue::Concrete(LuaValue::Function(f)),
                    ),
                    _ => LuaValue::Nil,
                };
                Some(call_function(&f, &args, None, file, state, limits, runtime))
            }
            _ => None,
        }
    };

    if let Some(result) = direct {
        let v = result?;
        state.push_node_loc(
            "call",
            file,
            call,
            Some(serde_json::json!({
                "callee": callee_desc,
                "args": args.iter().map(describe).collect::<Vec<_>>(),
                "ret": describe(&v),
                "direct": true,
            })),
        );
        return Ok(v);
    }

    let outcome = if let Some(ref m) = method {
        let receiver_val = resolve_receiver(&path, state);
        let recv_lua = symbolic_to_lua(&receiver_val);
        runtime.invoke_method(&recv_lua, m, &args, loc.clone())
    } else {
        let name = path.join(".");
        runtime.invoke_global(&name, &args, loc.clone())
    };

    match outcome {
        MockOutcome::Value(v) => {
            state.push_node_loc(
                "call",
                file,
                call,
                Some(serde_json::json!({
                    "callee": callee_desc,
                    "args": args.iter().map(describe).collect::<Vec<_>>(),
                    "ret": describe(&v),
                })),
            );
            Ok(v)
        }
        MockOutcome::SideEffect => {
            state.push_node_loc(
                "call",
                file,
                call,
                Some(serde_json::json!({
                    "callee": callee_desc,
                    "args": args.iter().map(describe).collect::<Vec<_>>(),
                    "ret": "nil",
                })),
            );
            Ok(SymbolicValue::nil())
        }
        MockOutcome::Unknown(api) => {
            state.push_node_loc(
                "unknown_api",
                file,
                call,
                Some(serde_json::json!({
                    "callee": callee_desc,
                    "api": api,
                    "args": args.iter().map(describe).collect::<Vec<_>>(),
                })),
            );
            Ok(SymbolicValue::Unknown(api))
        }
    }
}

fn resolve_callable(path: &[String], state: &ExecutionState) -> Option<SymbolicValue> {
    if path.is_empty() {
        return None;
    }
    let mut current = state.lookup(&path[0]);
    for part in &path[1..] {
        let next = if let SymbolicValue::Concrete(LuaValue::Table(t)) = &current {
            let key = LuaValue::String(part.clone());
            match t.borrow().index(&key) {
                value::IndexResult::Found(v) => v,
                value::IndexResult::NeedsMetaCall(_) => return None,
            }
        } else {
            return None;
        };
        current = next;
    }
    Some(current)
}

fn resolve_receiver(path: &[String], state: &ExecutionState) -> SymbolicValue {
    if path.is_empty() {
        return SymbolicValue::nil();
    }
    let mut current = state.lookup(&path[0]);
    for part in &path[1..] {
        let next = if let SymbolicValue::Concrete(LuaValue::Table(t)) = &current {
            let key = LuaValue::String(part.clone());
            t.borrow().get_direct(&key).unwrap_or_else(SymbolicValue::nil)
        } else {
            return SymbolicValue::nil();
        };
        current = next;
    }
    current
}

fn assign_field(
    varexpr: &full_moon::ast::VarExpression,
    value: SymbolicValue,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<(), String> {
    let suffixes: Vec<Suffix> = varexpr.suffixes().cloned().collect();
    if suffixes.is_empty() {
        return Ok(());
    }
    let mut receiver = eval_prefix(varexpr.prefix(), file, state, limits, runtime)?;
    for suffix in &suffixes[..suffixes.len() - 1] {
        if let Suffix::Index(idx) = suffix {
            let key = index_key(idx, file, state, limits, runtime)?;
            receiver = index_metatable(&receiver, &key);
        }
    }
    let last = &suffixes[suffixes.len() - 1];
    let key = match last {
        Suffix::Index(Index::Dot { name, .. }) => LuaValue::String(name.token().to_string()),
        Suffix::Index(Index::Brackets { expression, .. }) => {
            symbolic_to_lua(&eval_expr(expression, file, state, limits, runtime)?)
        }
        _ => return Ok(()),
    };
    if let SymbolicValue::Concrete(LuaValue::Table(t)) = &receiver {
        let key_dbg = format!("{:?}", &key);
        t.borrow_mut().newindex(key, value);
        state.push_node_loc(
            "assign_field",
            file,
            varexpr,
            Some(serde_json::json!({ "key": key_dbg })),
        );
    }
    Ok(())
}

fn collect_args(args: &FunctionArgs) -> Vec<Expression> {
    match args {
        FunctionArgs::Parentheses { arguments, .. } => arguments.iter().cloned().collect(),
        FunctionArgs::String(tok) => vec![Expression::String(tok.clone())],
        FunctionArgs::TableConstructor(tc) => vec![Expression::TableConstructor(tc.clone())],
        _ => Vec::new(),
    }
}

// -----------------------------------------------------------------------------------
// Operators
// -----------------------------------------------------------------------------------

fn eval_binop(lhs: &SymbolicValue, binop: &ast::BinOp, rhs: &SymbolicValue) -> SymbolicValue {
    use ast::BinOp;
    let l = symbolic_to_lua(lhs);
    let r = symbolic_to_lua(rhs);
    let result: Option<LuaValue> = match binop {
        BinOp::Plus(_) => num_op(&l, &r, |a, b| a + b).map(LuaValue::Number),
        BinOp::Minus(_) => num_op(&l, &r, |a, b| a - b).map(LuaValue::Number),
        BinOp::Star(_) => num_op(&l, &r, |a, b| a * b).map(LuaValue::Number),
        BinOp::Slash(_) => num_op(&l, &r, |a, b| a / b).map(LuaValue::Number),
        BinOp::Percent(_) => num_op(&l, &r, |a, b| a - (a / b).floor() * b).map(LuaValue::Number),
        BinOp::Caret(_) => num_op(&l, &r, |a, b| a.powf(b)).map(LuaValue::Number),
        BinOp::TwoDots(_) => string_concat(&l, &r).map(LuaValue::String),
        BinOp::And(_) => Some(if !lhs.is_truthy() { l } else { r }),
        BinOp::Or(_) => Some(if lhs.is_truthy() { l } else { r }),
        BinOp::LessThan(_) => cmp_op(&l, &r, |a, b| a < b).map(LuaValue::Bool),
        BinOp::LessThanEqual(_) => cmp_op(&l, &r, |a, b| a <= b).map(LuaValue::Bool),
        BinOp::GreaterThan(_) => cmp_op(&l, &r, |a, b| a > b).map(LuaValue::Bool),
        BinOp::GreaterThanEqual(_) => cmp_op(&l, &r, |a, b| a >= b).map(LuaValue::Bool),
        BinOp::TildeEqual(_) => cmp_op(&l, &r, |a, b| a != b).map(LuaValue::Bool).or(Some(LuaValue::Bool(true))),
        BinOp::TwoEqual(_) => cmp_op(&l, &r, |a, b| a == b).map(LuaValue::Bool).or(Some(LuaValue::Bool(false))),
        _ => None,
    };
    match result {
        Some(v) => SymbolicValue::Concrete(v),
        None => SymbolicValue::Unknown(format!("binop:{}", binop_short(binop))),
    }
}

fn eval_unop(unop: &UnOp, v: &SymbolicValue) -> SymbolicValue {
    use full_moon::ast::UnOp;
    let lua = symbolic_to_lua(v);
    match unop {
        UnOp::Minus(_) => {
            if let LuaValue::Number(n) = lua {
                SymbolicValue::from_number(-n)
            } else {
                SymbolicValue::Unknown("unop:neg".into())
            }
        }
        UnOp::Not(_) => SymbolicValue::from_bool(!v.is_truthy()),
        UnOp::Hash(_) => {
            if let LuaValue::Table(t) = &lua {
                SymbolicValue::from_number(t.borrow().array_len() as f64)
            } else if let LuaValue::String(s) = &lua {
                SymbolicValue::from_number(s.len() as f64)
            } else {
                SymbolicValue::Unknown("unop:len".into())
            }
        }
        _ => SymbolicValue::Unknown("unop".into()),
    }
}

fn num_op(l: &LuaValue, r: &LuaValue, f: fn(f64, f64) -> f64) -> Option<f64> {
    match (l, r) {
        (LuaValue::Number(a), LuaValue::Number(b)) => Some(f(*a, *b)),
        (LuaValue::String(a), LuaValue::Number(b)) => a.parse().ok().map(|x: f64| f(x, *b)),
        (LuaValue::Number(a), LuaValue::String(b)) => b.parse().ok().map(|x: f64| f(*a, x)),
        _ => None,
    }
}

fn cmp_op(l: &LuaValue, r: &LuaValue, f: fn(f64, f64) -> bool) -> Option<bool> {
    match (l, r) {
        (LuaValue::Number(a), LuaValue::Number(b)) => Some(f(*a, *b)),
        (LuaValue::String(a), LuaValue::String(b)) => Some(f(a.len() as f64, b.len() as f64)),
        _ => None,
    }
}

fn string_concat(l: &LuaValue, r: &LuaValue) -> Option<String> {
    let ls = lua_to_display(l)?;
    let rs = lua_to_display(r)?;
    Some(format!("{ls}{rs}"))
}

fn lua_to_display(v: &LuaValue) -> Option<String> {
    match v {
        LuaValue::String(s) => Some(s.clone()),
        LuaValue::Number(n) => Some(format_number(*n)),
        LuaValue::Bool(b) => Some(b.to_string()),
        LuaValue::Nil => Some("nil".into()),
        _ => None,
    }
}

// -----------------------------------------------------------------------------------
// Closures, method binding, native functions, generic-for, return
// -----------------------------------------------------------------------------------

fn make_function_value(
    name: String,
    body: &ast::FunctionBody,
    state: &ExecutionState,
) -> SymbolicValue {
    let params: Vec<String> = body
        .parameters()
        .iter()
        .filter_map(|p| match p {
            ast::Parameter::Name(tok) => Some(tok.token().to_string()),
            ast::Parameter::Ellipsis(_) => None,
            _ => None,
        })
        .collect();
    let is_vararg = body
        .parameters()
        .iter()
        .any(|p| matches!(p, ast::Parameter::Ellipsis(_)));
    let upvalues = state.locals.clone();
    let func = LuaFunction {
        name,
        params,
        is_vararg,
        upvalues,
        body: Some(Rc::new(body.block().clone())),
    };
    SymbolicValue::Concrete(LuaValue::Function(Rc::new(func)))
}

fn func_display_name(fd: &ast::FunctionDeclaration) -> String {
    let names: Vec<String> = fd.name().names().iter().map(|t| t.token().to_string()).collect();
    let base = names.join(".");
    match fd.name().method_name() {
        Some(m) => format!("{base}:{}", m.token()),
        None => base,
    }
}

fn bind_method_on_path(
    names: &[String],
    method: &str,
    func: SymbolicValue,
    state: &mut ExecutionState,
    file: &str,
    node: &dyn full_moon::node::Node,
) {
    let table = resolve_table_path(names, state);
    if let Some(t) = table {
        t.borrow_mut().set_direct(LuaValue::String(method.to_string()), func);
        state.push_node_loc(
            "method_bind",
            file,
            node,
            Some(serde_json::json!({ "path": names.join("."), "method": method })),
        );
    } else {
        state.push_node_loc(
            "method_bind_failed",
            file,
            node,
            Some(serde_json::json!({ "path": names.join("."), "method": method, "note": "receiver not a table" })),
        );
    }
}

fn set_field_on_path(names: &[String], value: SymbolicValue, state: &mut ExecutionState) {
    if names.len() < 2 {
        return;
    }
    let receiver_path = &names[..names.len() - 1];
    let field = names[names.len() - 1].clone();
    if let Some(t) = resolve_table_path(receiver_path, state) {
        t.borrow_mut()
            .set_direct(LuaValue::String(field), value);
    }
}

fn resolve_table_path(
    names: &[String],
    state: &mut ExecutionState,
) -> Option<Rc<RefCell<LuaTable>>> {
    if names.is_empty() {
        return None;
    }
    let first = state.lookup(&names[0]);
    let mut current = match &first {
        SymbolicValue::Concrete(LuaValue::Table(t)) => t.clone(),
        _ => {
            let t = Rc::new(RefCell::new(LuaTable::new()));
            let val = SymbolicValue::Concrete(LuaValue::Table(t.clone()));
            if state.locals.contains_key(&names[0]) {
                state.locals.insert(names[0].clone(), val);
            } else {
                state.globals.insert(names[0].clone(), val);
            }
            t
        }
    };
    for seg in &names[1..] {
        let key = LuaValue::String(seg.clone());
        let next = current.borrow().get_direct(&key);
        let next_table = match next {
            Some(SymbolicValue::Concrete(LuaValue::Table(t))) => t,
            _ => {
                let t = Rc::new(RefCell::new(LuaTable::new()));
                current
                    .borrow_mut()
                    .set_direct(key, SymbolicValue::Concrete(LuaValue::Table(t.clone())));
                t
            }
        };
        current = next_table;
    }
    Some(current)
}

pub(crate) fn call_function(
    callee: &LuaValue,
    args: &[SymbolicValue],
    receiver: Option<SymbolicValue>,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<SymbolicValue, String> {
    let func = match callee {
        LuaValue::Function(f) => f.clone(),
        _ => return Ok(SymbolicValue::nil()),
    };

    if func.body.is_none() {
        return Ok(call_native(&func.name, args, state));
    }

    let body = func.body.as_ref().unwrap().clone();

    if state.depth >= limits.max_depth {
        state.push_node(
            "call_depth_exceeded",
            Some(serde_json::json!({ "name": func.name, "max_depth": limits.max_depth })),
        );
        return Ok(SymbolicValue::nil());
    }

    let saved_locals = state.locals.clone();
    state.locals = func.upvalues.clone();
    for (i, name) in func.params.iter().enumerate() {
        let v = if i < args.len() {
            args[i].clone()
        } else {
            SymbolicValue::nil()
        };
        state.locals.insert(name.clone(), v);
    }
    if let Some(self_val) = receiver {
        state.locals.insert("self".to_string(), self_val);
    }
    state.depth += 1;
    state.returned = false;
    state.return_value = SymbolicValue::nil();

    state.push_node(
        "call_enter",
        Some(serde_json::json!({
            "name": func.name,
            "params": func.params,
            "args": args.iter().map(describe).collect::<Vec<_>>(),
        })),
    );

    let exec_result = exec_block(&body, file, state, limits, runtime);
    let ret = state.return_value.clone();

    state.locals = saved_locals;
    state.depth -= 1;
    state.returned = false;

    exec_result?;
    Ok(ret)
}

fn install_native_globals(state: &mut ExecutionState) {
    for name in [
        "setmetatable", "getmetatable", "tostring", "tonumber", "type", "pairs", "ipairs",
        "print", "assert", "error", "rawget", "rawset", "rawequal", "select", "next",
    ] {
        let stub = LuaFunction {
            name: name.to_string(),
            params: Vec::new(),
            is_vararg: true,
            upvalues: ImHashMap::new(),
            body: None,
        };
        state.globals.insert(
            name.to_string(),
            SymbolicValue::Concrete(LuaValue::Function(Rc::new(stub))),
        );
    }
}

fn call_native(name: &str, args: &[SymbolicValue], state: &mut ExecutionState) -> SymbolicValue {
    match name {
        "setmetatable" => {
            if args.len() >= 2 {
                if let (SymbolicValue::Concrete(LuaValue::Table(t)), SymbolicValue::Concrete(LuaValue::Table(mt))) =
                    (&args[0], &args[1])
                {
                    t.borrow_mut().set_metatable(Some(mt.clone()));
                    return args[0].clone();
                }
            }
            SymbolicValue::nil()
        }
        "getmetatable" => {
            if let Some(SymbolicValue::Concrete(LuaValue::Table(t))) = args.first() {
                if let Some(mt) = t.borrow().metatable.clone() {
                    return SymbolicValue::Concrete(LuaValue::Table(mt));
                }
            }
            SymbolicValue::nil()
        }
        "tostring" => {
            if let Some(v) = args.first() {
                return SymbolicValue::from_string(describe(v));
            }
            SymbolicValue::nil()
        }
        "tonumber" => {
            if let Some(SymbolicValue::Concrete(inner)) = args.first() {
                match inner {
                    LuaValue::Number(n) => return SymbolicValue::from_number(*n),
                    LuaValue::String(s) => {
                        if let Ok(n) = s.parse::<f64>() {
                            return SymbolicValue::from_number(n);
                        }
                    }
                    _ => {}
                }
            }
            SymbolicValue::nil()
        }
        "type" => {
            if let Some(v) = args.first() {
                let t = match v {
                    SymbolicValue::Concrete(LuaValue::Nil) => "nil",
                    SymbolicValue::Concrete(LuaValue::Bool(_)) => "boolean",
                    SymbolicValue::Concrete(LuaValue::Number(_)) => "number",
                    SymbolicValue::Concrete(LuaValue::String(_)) => "string",
                    SymbolicValue::Concrete(LuaValue::Table(_)) => "table",
                    SymbolicValue::Concrete(LuaValue::Function(_)) => "function",
                    SymbolicValue::Concrete(LuaValue::UserData(_)) => "userdata",
                    _ => "unknown",
                };
                return SymbolicValue::from_string(t);
            }
            SymbolicValue::nil()
        }
        "pairs" | "ipairs" => args.first().cloned().unwrap_or_else(SymbolicValue::nil),
        "print" => {
            state.push_node(
                "print",
                Some(serde_json::json!({
                    "args": args.iter().map(describe).collect::<Vec<_>>()
                })),
            );
            SymbolicValue::nil()
        }
        _ => SymbolicValue::Unknown(format!("native:{name}")),
    }
}

fn exec_last_stmt(
    last: &ast::LastStmt,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<(), String> {
    match last {
        ast::LastStmt::Return(ret) => {
            if let Some(first_expr) = ret.returns().iter().next() {
                state.return_value = eval_expr(first_expr, file, state, limits, runtime)?;
            } else {
                state.return_value = SymbolicValue::nil();
            }
            state.returned = true;
            state.push_node_loc(
                "return",
                file,
                ret,
                Some(serde_json::json!({ "val": describe(&state.return_value) })),
            );
        }
        ast::LastStmt::Break(_) => {
            state.returned = true;
            state.push_node("break", None);
        }
        _ => {}
    }
    Ok(())
}

enum IteratorKind {
    Pairs(SymbolicValue),
    Ipairs(SymbolicValue),
    Other,
}

fn classify_iterator(
    exprs: &[Expression],
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<IteratorKind, String> {
    if exprs.len() != 1 {
        return Ok(IteratorKind::Other);
    }
    let call = match &exprs[0] {
        Expression::FunctionCall(c) => c,
        _ => return Ok(IteratorKind::Other),
    };
    let name = match call.prefix() {
        Prefix::Name(tok) => tok.token().to_string(),
        _ => return Ok(IteratorKind::Other),
    };
    let arg_expr = {
        let mut found: Option<Expression> = None;
        for suffix in call.suffixes() {
            if let Suffix::Call(Call::AnonymousCall(fargs)) = suffix {
                let args = collect_args(fargs);
                if args.len() == 1 {
                    found = Some(args.into_iter().next().unwrap());
                }
            }
        }
        found
    };
    let Some(arg_expr) = arg_expr else {
        return Ok(IteratorKind::Other);
    };
    let table_val = eval_expr(&arg_expr, file, state, limits, runtime)?;
    match name.as_str() {
        "pairs" => Ok(IteratorKind::Pairs(table_val)),
        "ipairs" => Ok(IteratorKind::Ipairs(table_val)),
        _ => Ok(IteratorKind::Other),
    }
}

fn collect_table_entries(t: &LuaTable, ipairs_only: bool) -> Vec<(LuaValue, SymbolicValue)> {
    let mut entries = Vec::new();
    for (i, v) in t.array.iter().enumerate() {
        if matches!(v, SymbolicValue::Concrete(LuaValue::Nil)) {
            if ipairs_only {
                break;
            }
            continue;
        }
        entries.push((LuaValue::Number((i + 1) as f64), v.clone()));
    }
    if !ipairs_only {
        for (k, v) in t.map.iter() {
            if !matches!(v, SymbolicValue::Concrete(LuaValue::Nil)) {
                entries.push((k.clone(), v.clone()));
            }
        }
    }
    entries
}

fn run_for_entries(
    entries: &[(LuaValue, SymbolicValue)],
    names: &[String],
    block: &Block,
    file: &str,
    state: &mut ExecutionState,
    limits: Limits,
    runtime: &mut dyn MockRuntime,
) -> Result<(), String> {
    let prior: Vec<(String, Option<SymbolicValue>)> = names
        .iter()
        .map(|n| (n.clone(), state.locals.get(n).cloned()))
        .collect();

    for (iters, (key, value)) in entries.iter().enumerate() {
        if iters >= limits.max_loop_iters {
            state.push_node(
                "loop_budget",
                Some(serde_json::json!({ "kind": "generic_for", "max_iters": limits.max_loop_iters })),
            );
            break;
        }
        if !names.is_empty() {
            state.locals.insert(names[0].clone(), SymbolicValue::Concrete(key.clone()));
        }
        if names.len() > 1 {
            state.locals.insert(names[1].clone(), value.clone());
        }
        exec_block(block, file, state, limits, runtime)?;
        if state.returned {
            restore_loop_vars(state, &prior);
            return Ok(());
        }
        state.tick(limits)?;
    }
    restore_loop_vars(state, &prior);
    Ok(())
}

fn restore_loop_vars(state: &mut ExecutionState, prior: &[(String, Option<SymbolicValue>)]) {
    for (name, val) in prior {
        match val {
            Some(v) => {
                state.locals.insert(name.clone(), v.clone());
            }
            None => {
                state.locals.remove(name);
            }
        }
    }
}

// -----------------------------------------------------------------------------------
// Value helpers
// -----------------------------------------------------------------------------------

fn symbolic_to_lua(v: &SymbolicValue) -> LuaValue {
    match v {
        SymbolicValue::Concrete(inner) => inner.clone(),
        _ => LuaValue::Nil,
    }
}

fn parse_number(s: &str) -> f64 {
    let cleaned = s.replace('_', "");
    if let Ok(n) = cleaned.parse::<f64>() {
        return n;
    }
    if let Some(hex) = cleaned.strip_prefix("0x").or_else(|| cleaned.strip_prefix("0X")) {
        if let Ok(n) = i64::from_str_radix(hex, 16) {
            return n as f64;
        }
    }
    0.0
}

fn format_number(n: f64) -> String {
    if n.fract() == 0.0 && n.is_finite() {
        format!("{}", n as i64)
    } else {
        format!("{}", n)
    }
}

fn describe(v: &SymbolicValue) -> String {
    match v {
        SymbolicValue::Concrete(inner) => match inner {
            LuaValue::Nil => "nil".into(),
            LuaValue::Bool(b) => b.to_string(),
            LuaValue::Number(n) => format_number(*n),
            LuaValue::String(s) => format!("{:?}", s),
            LuaValue::Table(_) => "<table>".into(),
            LuaValue::Function(f) => format!("<fn:{}>", f.name),
            LuaValue::UserData(t) => format!("<{}>", t),
        },
        SymbolicValue::Symbolic(name, c) => format!("sym({name}|{})", c.expr),
        SymbolicValue::Unknown(u) => format!("unknown({})", u),
    }
}

fn unquote(raw: &str) -> String {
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

fn binop_short(b: &ast::BinOp) -> &'static str {
    use ast::BinOp;
    match b {
        BinOp::And(_) => "and",
        BinOp::Caret(_) => "^",
        BinOp::GreaterThan(_) => ">",
        BinOp::GreaterThanEqual(_) => ">=",
        BinOp::LessThan(_) => "<",
        BinOp::LessThanEqual(_) => "<=",
        BinOp::Minus(_) => "-",
        BinOp::Or(_) => "or",
        BinOp::Percent(_) => "%",
        BinOp::Plus(_) => "+",
        BinOp::Slash(_) => "/",
        BinOp::Star(_) => "*",
        BinOp::TildeEqual(_) => "~=",
        BinOp::TwoDots(_) => "..",
        BinOp::TwoEqual(_) => "==",
        _ => "?",
    }
}

fn expr_short(_e: &Expression) -> &'static str {
    "expr"
}
