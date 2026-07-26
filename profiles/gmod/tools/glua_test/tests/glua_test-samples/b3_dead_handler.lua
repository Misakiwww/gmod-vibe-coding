-- B3 regression: the canonical GetUpdateOnType dead_handler bug.
local control = vgui.Create("DTextEntry", parent)
control:SetText("initial")
control.OnValueChange = function(_, value)
    state = value
end
