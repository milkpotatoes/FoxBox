use mlua::{Lua, Result as LuaResult, Table, Value as LuaValue};
use std::path::Path;

use super::{HostContext, define_action, report_progress, require_data_dir};

/// Run a Lua script in an embedded Lua 5.4 runtime.
/// The script has access to:
///   foxbox.report_process(step, progress?)  — report progress
///   foxbox.define_action(id, label, icon?)  — define a custom action
///   foxbox.require_data_dir()               — get task data directory
///   print(...)                              — print to task log
pub fn run_lua_script(
    ctx: &HostContext,
    script_path: &Path,
    params: &serde_json::Value,
) -> Result<(), String> {
    let lua = Lua::new();

    // Create the `foxbox` module table
    let foxbox_table = lua.create_table().map_err(|e| format!("Lua error: {e}"))?;

    let ctx_clone = ctx.clone();
    let report_fn = lua.create_function(move |_, (step, progress): (String, Option<u32>)| {
        report_progress(&ctx_clone, &step, progress);
        Ok(())
    }).map_err(|e| format!("Lua error: {e}"))?;

    let ctx_clone = ctx.clone();
    let action_fn = lua.create_function(move |_, (id, label, icon): (String, String, Option<String>)| {
        define_action(&ctx_clone, &id, &label, icon.as_deref());
        Ok(())
    }).map_err(|e| format!("Lua error: {e}"))?;

    let ctx_clone = ctx.clone();
    let data_dir_fn = lua.create_function(move |_, ()| -> LuaResult<String> {
        require_data_dir(&ctx_clone).map_err(|e| mlua::Error::external(e))
    }).map_err(|e| format!("Lua error: {e}"))?;

    foxbox_table.set("report_process", report_fn).map_err(|e| format!("Lua error: {e}"))?;
    foxbox_table.set("define_action", action_fn).map_err(|e| format!("Lua error: {e}"))?;
    foxbox_table.set("require_data_dir", data_dir_fn).map_err(|e| format!("Lua error: {e}"))?;

    // Override print() to emit task-log events
    let ctx_clone = ctx.clone();
    let print_fn = lua.create_function(move |_, args: mlua::Variadic<mlua::String>| {
        let parts: Vec<String> = args.iter().filter_map(|s| s.to_str().ok().map(|v| v.to_string())).collect();
        let line = parts.join("\t");
        ctx_clone.log_stdout(&line);
        Ok(())
    }).map_err(|e| format!("Lua error: {e}"))?;

    // Set params as a global table
    let params_table = json_to_lua_table(&lua, params).map_err(|e| format!("Lua params error: {e}"))?;
    lua.globals().set("params", params_table).map_err(|e| format!("Lua error: {e}"))?;
    lua.globals().set("foxbox", foxbox_table).map_err(|e| format!("Lua error: {e}"))?;
    lua.globals().set("print", print_fn).map_err(|e| format!("Lua error: {e}"))?;

    // Read and execute the script
    let code = std::fs::read_to_string(script_path)
        .map_err(|e| format!("Failed to read Lua script: {e}"))?;

    lua.load(&code)
        .set_name(script_path.to_str().unwrap_or("script.lua"))
        .exec()
        .map_err(|e| format!("Lua execution error: {e}"))?;

    Ok(())
}

/// Convert a serde_json::Value to a mlua Table.
fn json_to_lua_table(lua: &Lua, value: &serde_json::Value) -> LuaResult<Table> {
    let table = lua.create_table()?;
    if let Some(obj) = value.as_object() {
        for (key, val) in obj {
            let lua_val = json_to_lua_value(lua, val)?;
            table.set(key.clone(), lua_val)?;
        }
    }
    Ok(table)
}

fn json_to_lua_value(lua: &Lua, value: &serde_json::Value) -> LuaResult<LuaValue> {
    match value {
        serde_json::Value::Null => Ok(LuaValue::Nil),
        serde_json::Value::Bool(b) => Ok(LuaValue::Boolean(*b)),
        serde_json::Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(LuaValue::Integer(i))
            } else if let Some(f) = n.as_f64() {
                Ok(LuaValue::Number(f))
            } else {
                Ok(LuaValue::Nil)
            }
        }
        serde_json::Value::String(s) => Ok(LuaValue::String(lua.create_string(s)?)),
        serde_json::Value::Array(arr) => {
            let table = lua.create_table()?;
            for (i, v) in arr.iter().enumerate() {
                table.set(i as i64 + 1, json_to_lua_value(lua, v)?)?;
            }
            Ok(LuaValue::Table(table))
        }
        serde_json::Value::Object(obj) => {
            let table = lua.create_table()?;
            for (k, v) in obj {
                table.set(k.clone(), json_to_lua_value(lua, v)?)?;
            }
            Ok(LuaValue::Table(table))
        }
    }
}
