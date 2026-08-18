use rquickjs::{Context, Function, Object, Runtime as JsRuntime};
use rquickjs::function::{Opt, Rest};
use std::path::Path;

use super::{HostContext, define_action, report_progress, require_data_dir};

/// Run a JavaScript script in an embedded QuickJS runtime.
/// The script has access to:
///   foxbox.reportProcess(step, progress?)  — report progress
///   foxbox.defineAction(id, label, icon?)  — define a custom action
///   foxbox.requireDataDir()                — get task data directory
///   console.log(...)                       — print to task log
pub fn run_js_script(
    ctx: &HostContext,
    script_path: &Path,
    params: &serde_json::Value,
) -> Result<(), String> {
    let mut rt = JsRuntime::new().map_err(|e| format!("Failed to create JS runtime: {e}"))?;
    let context = Context::full(&mut rt).map_err(|e| format!("Failed to create JS context: {e}"))?;

    // Clone HostContext for each closure — it's 'static so this is fine
    let host_report = ctx.clone();
    let host_action = ctx.clone();
    let host_datadir = ctx.clone();
    let host_log = ctx.clone();
    let host_err = ctx.clone();

    context.with(|ctx| {
        // Create the `foxbox` global object
        let foxbox = Object::new(ctx.clone())
            .map_err(|e| format!("JS error: {e}"))?;

        // foxbox.reportProcess(step, progress?)
        let report_fn = Function::new(ctx.clone(), move |step: String, progress: Opt<u32>| {
            report_progress(&host_report, &step, progress.0);
        })
        .map_err(|e| format!("JS error creating reportProcess: {e}"))?;

        // foxbox.defineAction(id, label, icon?)
        let action_fn = Function::new(ctx.clone(), move |id: String, label: String, icon: Opt<String>| {
            define_action(&host_action, &id, &label, icon.0.as_deref());
        })
        .map_err(|e| format!("JS error creating defineAction: {e}"))?;

        // foxbox.requireDataDir()
        let data_dir_fn = Function::new(ctx.clone(), move || -> Result<String, rquickjs::Error> {
            require_data_dir(&host_datadir).map_err(|e| rquickjs::Error::new_into_js_message("string", "requireDataDir", e))
        })
        .map_err(|e| format!("JS error creating requireDataDir: {e}"))?;

        foxbox.set("reportProcess", report_fn).map_err(|e| format!("JS error: {e}"))?;
        foxbox.set("defineAction", action_fn).map_err(|e| format!("JS error: {e}"))?;
        foxbox.set("requireDataDir", data_dir_fn).map_err(|e| format!("JS error: {e}"))?;

        ctx.globals().set("foxbox", foxbox).map_err(|e| format!("JS error: {e}"))?;

        // Override console.log to emit task-log events
        let console_obj = Object::new(ctx.clone()).map_err(|e| format!("JS error: {e}"))?;

        let log_fn = Function::new(ctx.clone(), move |args: Rest<String>| {
            let line = args.0.join(" ");
            host_log.log_stdout(&line);
        })
        .map_err(|e| format!("JS error creating console.log: {e}"))?;

        let error_fn = Function::new(ctx.clone(), move |args: Rest<String>| {
            let line = args.0.join(" ");
            host_err.log_stderr(&line);
        })
        .map_err(|e| format!("JS error creating console.error: {e}"))?;

        console_obj.set("log", log_fn).map_err(|e| format!("JS error: {e}"))?;
        console_obj.set("error", error_fn).map_err(|e| format!("JS error: {e}"))?;
        ctx.globals().set("console", console_obj).map_err(|e| format!("JS error: {e}"))?;

        // Set params as a global
        let params_str = serde_json::to_string(params).unwrap_or_else(|_| "{}".to_string());
        let params_js: rquickjs::Value = ctx
            .json_parse(params_str.as_str())
            .map_err(|e| format!("JS params parse error: {e}"))?;
        ctx.globals().set("params", params_js).map_err(|e| format!("JS error: {e}"))?;

        // Read and execute the script
        let code = std::fs::read_to_string(script_path)
            .map_err(|e| format!("Failed to read JS script: {e}"))?;

        ctx.eval::<(), _>(code)
            .map_err(|e| format!("JS execution error: {e}"))?;

        Ok(())
    })
}
