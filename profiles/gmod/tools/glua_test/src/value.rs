//! Component B1-3: SymbolicValue + LuaValue + LuaTable (基础) + B2 metatables.
//!
//! Design ref: `.trellis/tasks/07-16-glua-sim-engine/design.md` §"核心数据结构".
//! Three-state symbolic value + Lua runtime value types + table with persistent fields
//! (im-rc for cheap structural sharing on DFS fork) + __index/__newindex metamethod chains.

use std::cell::RefCell;
use std::rc::Rc;

use im_rc::HashMap as ImHashMap;
use im_rc::Vector as ImVector;

/// Symbolic value tri-state (design.md §"核心数据结构").
#[derive(Clone, Debug)]
pub enum SymbolicValue {
    Concrete(LuaValue),
    Symbolic(String, Constraint),
    Unknown(String),
}

#[derive(Clone, Debug)]
pub struct Constraint {
    pub expr: String,
}

impl Constraint {
    pub fn new(expr: impl Into<String>) -> Self {
        Self { expr: expr.into() }
    }
}

impl SymbolicValue {
    pub fn nil() -> Self {
        SymbolicValue::Concrete(LuaValue::Nil)
    }
    pub fn from_bool(b: bool) -> Self {
        SymbolicValue::Concrete(LuaValue::Bool(b))
    }
    pub fn from_number(n: f64) -> Self {
        SymbolicValue::Concrete(LuaValue::Number(n))
    }
    pub fn from_string(s: impl Into<String>) -> Self {
        SymbolicValue::Concrete(LuaValue::String(s.into()))
    }

    /// Lua truthiness: Nil and false are falsy; everything else (incl. 0 and "") is truthy.
    pub fn is_truthy(&self) -> bool {
        match self {
            SymbolicValue::Concrete(LuaValue::Nil) => false,
            SymbolicValue::Concrete(LuaValue::Bool(false)) => false,
            SymbolicValue::Concrete(_) => true,
            SymbolicValue::Symbolic(_, _) => true,
            SymbolicValue::Unknown(_) => true,
        }
    }
}

/// Lua runtime value types. UserData carries a string type tag (full Player/Entity mock is
/// a second-phase deliverable per prd.md §非目标).
#[derive(Clone, Debug)]
pub enum LuaValue {
    Nil,
    Bool(bool),
    Number(f64),
    String(String),
    Table(Rc<RefCell<LuaTable>>),
    Function(Rc<LuaFunction>),
    UserData(String),
}

/// A Lua function. Closures capture their defining environment's upvalues.
#[derive(Clone, Debug)]
pub struct LuaFunction {
    pub name: String,
    pub params: Vec<String>,
    pub is_vararg: bool,
    pub upvalues: ImHashMap<String, SymbolicValue>,
    /// The function body, shared by Rc so forks/aliases don't clone the AST.
    /// None marks a "native"/builtin function (setmetatable/print/...) dispatched in executor.
    pub body: Option<Rc<full_moon::ast::Block>>,
}

impl LuaValue {
    pub fn as_truthy_bool(&self) -> Option<bool> {
        match self {
            LuaValue::Nil => Some(false),
            LuaValue::Bool(b) => Some(*b),
            _ => Some(true),
        }
    }
}

/// A Lua table. Persistent fields (im-rc) make DFS fork a cheap clone (design.md §"持久化状态 fork").
#[derive(Debug, Default)]
pub struct LuaTable {
    pub map: ImHashMap<LuaValue, SymbolicValue>,
    pub array: ImVector<SymbolicValue>,
    /// Shared metatable (__index / __newindex). Stored as Rc<RefCell<LuaTable>> so a
    /// metatable is itself a first-class table value and getmetatable can return it.
    pub metatable: Option<Rc<RefCell<LuaTable>>>,
}

impl LuaTable {
    pub fn new() -> Self {
        Self::default()
    }

    /// Direct field read WITHOUT walking the __index metamethod chain.
    pub fn get_direct(&self, key: &LuaValue) -> Option<SymbolicValue> {
        if let LuaValue::Number(n) = key {
            if n.fract() == 0.0 && *n >= 1.0 {
                let i = *n as usize - 1;
                return self.array.get(i).cloned();
            }
        }
        self.map.get(key).cloned()
    }

    /// Direct field write WITHOUT triggering __newindex. Returns the previous value, if any.
    pub fn set_direct(&mut self, key: LuaValue, value: SymbolicValue) -> Option<SymbolicValue> {
        if let LuaValue::Number(n) = &key {
            if n.fract() == 0.0 && *n >= 1.0 {
                let i = *n as usize - 1;
                while self.array.len() < i {
                    self.array.push_back(SymbolicValue::nil());
                }
                if i < self.array.len() {
                    let prev = self.array.get(i).cloned();
                    self.array.set(i, value);
                    return prev;
                }
                self.array.push_back(value);
                return None;
            }
        }
        self.map.insert(key, value)
    }

    pub fn array_len(&self) -> usize {
        let mut len = self.array.len();
        while len > 0 {
            if matches!(self.array.get(len - 1), Some(SymbolicValue::Concrete(LuaValue::Nil))) {
                len -= 1;
            } else {
                break;
            }
        }
        len
    }

    /// Set (or clear) the metatable.
    pub fn set_metatable(&mut self, mt: Option<Rc<RefCell<LuaTable>>>) {
        self.metatable = mt;
    }

    /// Read a field WITH the full __index metamethod chain (PiL 13.4.1).
    pub fn index(&self, key: &LuaValue) -> IndexResult {
        if let Some(v) = self.get_direct(key) {
            if !matches!(v, SymbolicValue::Concrete(LuaValue::Nil)) {
                return IndexResult::Found(v);
            }
        }
        let mut current_mt = self.metatable.clone();
        while let Some(mt) = current_mt {
            let next_mt;
            {
                let mt_ref = mt.borrow();
                match mt_ref.get_direct(&LuaValue::String("__index".into())) {
                    Some(SymbolicValue::Concrete(LuaValue::Table(proxy))) => {
                        return proxy.borrow().index(key);
                    }
                    Some(SymbolicValue::Concrete(LuaValue::Function(f))) => {
                        return IndexResult::NeedsMetaCall(f);
                    }
                    _ => {}
                }
                next_mt = mt_ref.metatable.clone();
            }
            current_mt = next_mt;
        }
        IndexResult::Found(SymbolicValue::nil())
    }

    /// Write a field WITH the __newindex metamethod chain (PiL 13.4.4).
    pub fn newindex(&mut self, key: LuaValue, value: SymbolicValue) -> NewIndexResult {
        let already_present = self
            .get_direct(&key)
            .map(|v| !matches!(v, SymbolicValue::Concrete(LuaValue::Nil)))
            .unwrap_or(false);
        if already_present {
            self.set_direct(key, value);
            return NewIndexResult::Written;
        }
        let mut current_mt = self.metatable.clone();
        while let Some(mt) = current_mt {
            let next_mt;
            {
                let mt_ref = mt.borrow();
                match mt_ref.get_direct(&LuaValue::String("__newindex".into())) {
                    Some(SymbolicValue::Concrete(LuaValue::Table(proxy))) => {
                        drop(mt_ref);
                        proxy.borrow_mut().set_direct(key, value);
                        return NewIndexResult::Written;
                    }
                    Some(SymbolicValue::Concrete(LuaValue::Function(f))) => {
                        return NewIndexResult::NeedsMetaCall(f);
                    }
                    _ => {}
                }
                next_mt = mt_ref.metatable.clone();
            }
            current_mt = next_mt;
        }
        self.set_direct(key, value);
        NewIndexResult::Written
    }
}

#[derive(Clone, Debug)]
pub enum IndexResult {
    Found(SymbolicValue),
    NeedsMetaCall(Rc<LuaFunction>),
}

#[derive(Clone, Debug)]
pub enum NewIndexResult {
    Written,
    NeedsMetaCall(Rc<LuaFunction>),
}

impl PartialEq for LuaValue {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (LuaValue::Nil, LuaValue::Nil) => true,
            (LuaValue::Bool(a), LuaValue::Bool(b)) => a == b,
            (LuaValue::Number(a), LuaValue::Number(b)) => a == b,
            (LuaValue::String(a), LuaValue::String(b)) => a == b,
            (LuaValue::Table(a), LuaValue::Table(b)) => Rc::ptr_eq(a, b),
            (LuaValue::Function(a), LuaValue::Function(b)) => Rc::ptr_eq(a, b),
            (LuaValue::UserData(a), LuaValue::UserData(b)) => a == b,
            _ => false,
        }
    }
}

impl Eq for LuaValue {}

impl std::hash::Hash for LuaValue {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        std::mem::discriminant(self).hash(state);
        match self {
            LuaValue::Nil => {}
            LuaValue::Bool(b) => b.hash(state),
            LuaValue::Number(n) => n.to_bits().hash(state),
            LuaValue::String(s) => s.hash(state),
            LuaValue::Table(t) => (Rc::as_ptr(t) as usize).hash(state),
            LuaValue::Function(f) => (Rc::as_ptr(f) as usize).hash(state),
            LuaValue::UserData(s) => s.hash(state),
        }
    }
}
