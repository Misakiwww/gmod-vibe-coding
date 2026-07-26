//! B3 vgui mock domain: vgui.Create / vgui.Register + DTextEntry behavior contract.
//!
//! Design ref: design.md §"组件 3:GMod Mock Runtime" (vgui row) and §"Anomaly 类型".

use std::cell::RefCell;
use std::rc::Rc;

use crate::mock::{high_anomaly, MockOutcome, MockRuntime};
use crate::report::{Anomaly, SourceLoc};
use crate::value::{LuaTable, LuaValue, SymbolicValue};

pub struct VguiRuntime {
    classes: std::collections::HashMap<String, Rc<RefCell<LuaTable>>>,
    text_entries: Vec<TextEntryInstance>,
    anomalies: Vec<Anomaly>,
}

struct TextEntryInstance {
    instance: Rc<RefCell<LuaTable>>,
    created_at: Option<SourceLoc>,
}

impl VguiRuntime {
    pub fn new() -> Self {
        let mut me = Self {
            classes: std::collections::HashMap::new(),
            text_entries: Vec::new(),
            anomalies: Vec::new(),
        };
        me.seed_builtin_classes();
        me
    }

    fn seed_builtin_classes(&mut self) {
        let dtext = self.new_builtin_panel();
        {
            let mut t = dtext.borrow_mut();
            t.set_direct(
                LuaValue::String("UpdateOnType".into()),
                SymbolicValue::Concrete(LuaValue::Bool(false)),
            );
            t.set_direct(
                LuaValue::String("__mock_is_textentry".into()),
                SymbolicValue::Concrete(LuaValue::Bool(true)),
            );
        }
        self.classes.insert("DTextEntry".to_string(), dtext);

        for name in ["DPanel", "DButton", "DLabel", "DScrollPanel", "DFrame", "DComboBox"] {
            self.classes.insert(name.to_string(), self.new_builtin_panel());
        }
    }

    fn new_builtin_panel(&self) -> Rc<RefCell<LuaTable>> {
        t_rc(LuaTable::new())
    }

    fn vgui_create(&mut self, class: &str, _args: &[SymbolicValue], loc: Option<SourceLoc>) -> MockOutcome {
        let Some(class_panel) = self.classes.get(class).cloned() else {
            return MockOutcome::Unknown(format!("api:vgui.Create({class})"));
        };

        let instance = t_rc(LuaTable::new());
        let mt = {
            let mut mt = LuaTable::new();
            mt.set_direct(
                LuaValue::String("__index".into()),
                SymbolicValue::Concrete(LuaValue::Table(class_panel.clone())),
            );
            mt
        };
        instance.borrow_mut().set_metatable(Some(t_rc(mt)));

        if class_derives_textentry(&class_panel) {
            instance.borrow_mut().set_direct(
                LuaValue::String("UpdateOnType".into()),
                SymbolicValue::Concrete(LuaValue::Bool(false)),
            );
            self.text_entries.push(TextEntryInstance {
                instance: instance.clone(),
                created_at: loc,
            });
        }

        MockOutcome::Value(SymbolicValue::Concrete(LuaValue::Table(instance)))
    }

    fn vgui_register(&mut self, args: &[SymbolicValue]) -> MockOutcome {
        let mut iter = args.iter();
        let Some(name) = string_arg(iter.next()) else {
            return MockOutcome::SideEffect;
        };
        let Some(panel) = table_arg(iter.next()) else {
            return MockOutcome::SideEffect;
        };
        if let Some(SymbolicValue::Concrete(LuaValue::String(base_name))) = iter.next() {
            if let Some(base_panel) = self.classes.get(base_name.as_str()).cloned() {
                let mt = {
                    let mut mt = LuaTable::new();
                    mt.set_direct(
                        LuaValue::String("__index".into()),
                        SymbolicValue::Concrete(LuaValue::Table(base_panel)),
                    );
                    mt
                };
                panel.borrow_mut().set_metatable(Some(t_rc(mt)));
            }
        }
        if class_derives_textentry(&panel) {
            panel.borrow_mut().set_direct(
                LuaValue::String("__mock_is_textentry".into()),
                SymbolicValue::Concrete(LuaValue::Bool(true)),
            );
        }
        self.classes.insert(name, panel);
        MockOutcome::SideEffect
    }

    fn invoke_panel_method(
        &mut self,
        receiver: &LuaValue,
        method: &str,
        args: &[SymbolicValue],
        _loc: Option<SourceLoc>,
    ) -> MockOutcome {
        let LuaValue::Table(t) = receiver else {
            return MockOutcome::Unknown(format!("method:{method}(non-table)"));
        };
        match method {
            "SetUpdateOnType" => {
                if let Some(SymbolicValue::Concrete(LuaValue::Bool(b))) = args.first() {
                    t.borrow_mut().set_direct(
                        LuaValue::String("UpdateOnType".into()),
                        SymbolicValue::Concrete(LuaValue::Bool(*b)),
                    );
                }
                MockOutcome::SideEffect
            }
            "SetText" => {
                let v = args.first().cloned().unwrap_or_else(SymbolicValue::nil);
                t.borrow_mut().set_direct(LuaValue::String("_text".into()), v);
                MockOutcome::SideEffect
            }
            "GetValue" | "GetText" => {
                let v = t
                    .borrow()
                    .get_direct(&LuaValue::String("_text".into()))
                    .unwrap_or_else(|| SymbolicValue::from_string(""));
                MockOutcome::Value(v)
            }
            "GetUpdateOnType" => {
                let v = t
                    .borrow()
                    .get_direct(&LuaValue::String("UpdateOnType".into()))
                    .unwrap_or_else(|| SymbolicValue::from_bool(false));
                MockOutcome::Value(v)
            }
            _ => MockOutcome::SideEffect,
        }
    }

    pub fn analyze_dead_handlers(&mut self) {
        let instances: Vec<(Rc<RefCell<LuaTable>>, Option<SourceLoc>)> = self
            .text_entries
            .iter()
            .map(|te| (te.instance.clone(), te.created_at.clone()))
            .collect();
        for (instance, loc) in instances {
            let has_ovc = callback_bound(&instance, "OnValueChange");
            let update_on_type = read_bool_field(&instance, "UpdateOnType");
            if has_ovc && !update_on_type {
                self.anomalies.push(high_anomaly(
                    "dead_handler",
                    "OnValueChange bound but never triggered: UpdateOnType defaults to false, \
                     so keystrokes drive OnTextChanged but never OnValueChange. The handler is \
                     dead weight — text edits won't reach it.",
                    "call control:SetUpdateOnType(true) on this DTextEntry (or set it in Init)",
                    loc,
                ));
            }
        }
    }
}

impl Default for VguiRuntime {
    fn default() -> Self {
        Self::new()
    }
}

impl MockRuntime for VguiRuntime {
    fn invoke_global(
        &mut self,
        name: &str,
        args: &[SymbolicValue],
        loc: Option<SourceLoc>,
    ) -> MockOutcome {
        match name {
            "vgui.Create" => {
                let class = string_arg(args.first()).unwrap_or_default();
                self.vgui_create(&class, args, loc)
            }
            "vgui.Register" => self.vgui_register(args),
            "vgui.GetControlTable" => {
                let class = string_arg(args.first()).unwrap_or_default();
                if self.classes.contains_key(&class) {
                    MockOutcome::Value(SymbolicValue::Concrete(LuaValue::Table(t_rc(
                        LuaTable::new(),
                    ))))
                } else {
                    MockOutcome::Value(SymbolicValue::nil())
                }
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
        self.invoke_panel_method(receiver, method, args, loc)
    }

    fn drain_anomalies(&mut self) -> Vec<Anomaly> {
        self.analyze_dead_handlers();
        std::mem::take(&mut self.anomalies)
    }
}

fn t_rc(t: LuaTable) -> Rc<RefCell<LuaTable>> {
    Rc::new(RefCell::new(t))
}

fn string_arg(v: Option<&SymbolicValue>) -> Option<String> {
    match v? {
        SymbolicValue::Concrete(LuaValue::String(s)) => Some(s.clone()),
        _ => None,
    }
}

fn table_arg(v: Option<&SymbolicValue>) -> Option<Rc<RefCell<LuaTable>>> {
    match v? {
        SymbolicValue::Concrete(LuaValue::Table(t)) => Some(t.clone()),
        _ => None,
    }
}

fn class_derives_textentry(class_panel: &Rc<RefCell<LuaTable>>) -> bool {
    let mut current = Some(class_panel.clone());
    while let Some(panel) = current {
        let is_te = panel
            .borrow()
            .get_direct(&LuaValue::String("__mock_is_textentry".into()))
            .map(|v| matches!(v, SymbolicValue::Concrete(LuaValue::Bool(true))))
            .unwrap_or(false);
        if is_te {
            return true;
        }
        let next = panel.borrow().metatable.as_ref().and_then(|mt| {
            mt.borrow()
                .get_direct(&LuaValue::String("__index".into()))
                .and_then(|v| match v {
                    SymbolicValue::Concrete(LuaValue::Table(t)) => Some(t),
                    _ => None,
                })
        });
        current = next;
    }
    false
}

fn callback_bound(instance: &Rc<RefCell<LuaTable>>, callback: &str) -> bool {
    if let Some(SymbolicValue::Concrete(LuaValue::Function(_))) = instance
        .borrow()
        .get_direct(&LuaValue::String(callback.into()))
    {
        return true;
    }
    if let SymbolicValue::Concrete(v) = instance
        .borrow()
        .index(&LuaValue::String(callback.into()))
        .found_value()
    {
        return matches!(v, LuaValue::Function(_));
    }
    false
}

fn read_bool_field(instance: &Rc<RefCell<LuaTable>>, field: &str) -> bool {
    matches!(
        instance.borrow().get_direct(&LuaValue::String(field.into())),
        Some(SymbolicValue::Concrete(LuaValue::Bool(true)))
    )
}

trait IndexResultExt {
    fn found_value(self) -> SymbolicValue;
}

impl IndexResultExt for crate::value::IndexResult {
    fn found_value(self) -> SymbolicValue {
        match self {
            crate::value::IndexResult::Found(v) => v,
            crate::value::IndexResult::NeedsMetaCall(_) => SymbolicValue::nil(),
        }
    }
}
