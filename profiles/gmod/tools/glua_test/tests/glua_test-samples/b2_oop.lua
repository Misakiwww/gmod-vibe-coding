-- B2 validation: OOP method definition + method call via __index.
local t = {}
function t:foo()
    return 42
end
print(t:foo())
