-- B3 regression: the SAME pattern but with SetUpdateOnType(true) called — clean.
local control = vgui.Create("DTextEntry", parent)
control:SetText("initial")
control:SetUpdateOnType(true)
control.OnValueChange = function(_, value)
    state = value
end
