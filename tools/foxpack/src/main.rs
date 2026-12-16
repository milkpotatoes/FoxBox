//! foxpack — unified icon-pack proxy for FoxBox.
//!
//! FoxBox never parses pack formats itself. It spawns:
//!
//! ```text
//! foxpack <pack> [--allow-exec] [--sandbox auto|on|off] [--sandbox-bin B]
//! ```
//!
//! and consumes a normalized JSONL event stream on stdout:
//!
//! ```text
//! {"event":"manifest","entries":{"com.example.app":{"file":"icons/….png","sha256":"…","mime":"image/png","app_name":"示例"}}}
//! {"event":"icon","bundle":"com.example.app","data":"<base64>"}
//! {"event":"blacklist","map":{"com.bad.app":"reason"}}
//! {"event":"done","missing_files":N,"skipped":N}
//! ```
//!
//! Carriers: directory, .zip, .tar, .tar/.tar.gz, executable pack (--allow-exec;
//! bwrap-sandboxed when available). sha256 is the importer's trust anchor:
//! verified here where present, forwarded for re-verification by FoxBox.
//!
//! Exit codes: 0 ok, 1 error, 42 executable pack needs --allow-exec.

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::{BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use base64::Engine;

const MAX_MANIFEST_BYTES: u64 = 8 * 1024 * 1024;
const MAX_ICON_BYTES: u64 = 4 * 1024 * 1024;
const MAX_TOTAL_BYTES: u64 = 256 * 1024 * 1024;
const MAX_ENTRIES: usize = 20_000;
const EXEC_TIMEOUT_MS: u64 = 30_000;

pub const EXIT_CONFIRM: i32 = 42;

fn main() {
    if let Err(e) = run() {
        eprintln!("foxpack: {e}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    let argv: Vec<String> = std::env::args().collect();
    let mut pack: Option<String> = None;
    let mut allow_exec = false;
    let mut sandbox = String::from("auto");
    let mut sandbox_bin = String::from("bwrap");
    let mut extra_args: Vec<String> = Vec::new();
    let mut extra_env: Vec<(String, String)> = Vec::new();
    let mut i = 1;
    while i < argv.len() {
        match argv[i].as_str() {
            "--allow-exec" => allow_exec = true,
            "--arg" => {
                i += 1;
                extra_args.push(argv.get(i).cloned().ok_or("--arg needs a value")?);
            }
            "--env" => {
                i += 1;
                let kv = argv.get(i).cloned().ok_or("--env needs K=V")?;
                let (k, v) = kv.split_once('=').ok_or("--env expects KEY=VALUE")?;
                extra_env.push((k.to_string(), v.to_string()));
            }
            "--sandbox" => {
                i += 1;
                sandbox = argv.get(i).cloned().ok_or("--sandbox needs a value")?;
            }
            "--sandbox-bin" => {
                i += 1;
                sandbox_bin = argv.get(i).cloned().ok_or("--sandbox-bin needs a value")?;
            }
            "-h" | "--help" => {
                usage();
                return Ok(());
            }
            a if a.starts_with("--") => return Err(format!("unknown flag: {a}")),
            _ => {
                if pack.is_some() {
                    return Err("multiple pack arguments".into());
                }
                pack = Some(argv[i].clone());
            }
        }
        i += 1;
    }
    let pack = pack.ok_or_else(|| {
        usage();
        "missing <pack> argument".to_string()
    })?;
    let out = std::io::stdout();
    let mut w = out.lock();

    let path = PathBuf::from(&pack);
    if path.is_dir() {
        return emit_from_source(Source::Dir(path), &mut w);
    }
    let mut probe = [0u8; 8];
    let mut f = std::fs::File::open(&path).map_err(|e| format!("open {pack}: {e}"))?;
    let n = f.read(&mut probe).unwrap_or(0);
    drop(f);
    if n < 2 {
        return Err(format!("{pack}: too small to identify"));
    }
    let kind = classify(&probe);
    match kind {
        Kind::Zip => emit_from_source(Source::Zip(path), &mut w),
        Kind::Gzip => emit_from_source(Source::TarGz(path), &mut w),
        Kind::Exe => {
            if !allow_exec {
                eprintln!("foxpack: EXEC_CONFIRM required — {pack} is an executable icon pack; rerun with --allow-exec");
                std::process::exit(EXIT_CONFIRM);
            }
            emit_from_exec(&path, &sandbox, &sandbox_bin, &extra_args, &extra_env, &mut w)
        }
        Kind::Unknown => {
            if looks_like_tar(&path) {
                emit_from_source(Source::Tar(path), &mut w)
            } else {
                Err(format!("{pack}: unrecognized icon pack format"))
            }
        }
    }
}

fn usage() {
    eprintln!(
        "usage: foxpack <pack> [--allow-exec] [--sandbox auto|on|off] [--sandbox-bin PATH]\n\
         \n\
         <pack>: directory | .zip | .tar | .tar(.gz) | executable pack\n\
         Emits a normalized JSONL event stream (manifest/icon/blacklist/done) on stdout.\n\
         Exit 42: executable pack requires --allow-exec."
    );
}

#[derive(PartialEq)]
enum Kind {
    Zip,
    Gzip,
    Exe,
    Unknown,
}

fn classify(p: &[u8]) -> Kind {
    if p.starts_with(b"PK\x03\x04") || p.starts_with(b"PK\x05\x06") {
        Kind::Zip
    } else if p.starts_with(&[0x1f, 0x8b]) {
        Kind::Gzip
    } else if p.starts_with(b"\x7fELF")
        || p.starts_with(b"MZ")
        || p.starts_with(b"#!")
        || p.starts_with(&[0xca, 0xfe, 0xba, 0xbe])
    {
        Kind::Exe
    } else {
        Kind::Unknown
    }
}

/// tar headers may start with arbitrary member names, so detection needs the
/// full 512-byte block: magic at 257, plus basic field sanity.
fn looks_like_tar(path: &Path) -> bool {
    let Ok(mut f) = std::fs::File::open(path) else {
        return false;
    };
    let mut blk = [0u8; 512];
    if f.read_exact(&mut blk).is_err() {
        return false;
    }
    if &blk[257..263] == b"ustar\0" || &blk[257..262] == b"ustar" {
        return true;
    }
    // Heuristic fallback (old GNU/Non-USTAR writers): printable name,
    // valid octal size/mode, known typeflag.
    let name_ok = blk[0..100]
        .iter()
        .take_while(|&&b| b != 0)
        .all(|&b| b.is_ascii_graphic() || b == b'/' || b == b' ');
    let name_has = blk[0] != 0;
    let size_ok = std::str::from_utf8(&blk[124..135])
        .map(|s| s.trim_matches(|c: char| c == '\0' || c == ' ').chars().all(|c| c.is_ascii_digit() && c < '8'))
        .unwrap_or(false);
    let typeflag_ok = matches!(blk[156], 0 | b'0' | b'5' | b'L' | b'x' | b'g');
    name_ok && name_has && size_ok && typeflag_ok
}

enum Source {
    Dir(PathBuf),
    Zip(PathBuf),
    Tar(PathBuf),
    TarGz(PathBuf),
}

/// Load every named member of the carrier into a map (name -> bytes).
fn load_entries(src: Source) -> Result<BTreeMap<String, Vec<u8>>, String> {
    let mut map: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    let mut total = 0u64;
    match src {
        Source::Dir(root) => {
            let mf = root.join("manifest.json");
            if !mf.is_file() {
                return Err(format!("{}: directory has no manifest.json", root.display()));
            }
            for rel in ["manifest.json", "blacklist.json"] {
                let p = root.join(rel);
                if let Ok(b) = read_capped_file(&p, MAX_MANIFEST_BYTES) {
                    total += b.len() as u64;
                    map.insert(rel.into(), b);
                }
            }
            // Collect icon files referenced by the manifest (avoids arbitrary walks).
            let mf_bytes = map.get("manifest.json").cloned().unwrap_or_default();
            let j: serde_json::Value = serde_json::from_slice(&mf_bytes)
                .map_err(|e| format!("manifest.json: {e}"))?;
            let entries = j
                .get("entries")
                .and_then(|v| v.as_object())
                .ok_or("manifest.json: missing \"entries\"")?;
            if entries.len() > MAX_ENTRIES {
                return Err("manifest too large".into());
            }
            for (_b, meta) in entries {
                let Some(file) = meta.get("file").and_then(|v| v.as_str()) else {
                    continue;
                };
                if !safe_rel(file) {
                    continue;
                }
                let p = root.join(file);
                if let Ok(b) = read_capped_file(&p, MAX_ICON_BYTES) {
                    total += b.len() as u64;
                    if total > MAX_TOTAL_BYTES {
                        return Err("total size exceeds cap".into());
                    }
                    map.insert(file.to_string(), b);
                }
            }
        }
        Source::Zip(path) => {
            let f = std::fs::File::open(&path).map_err(|e| format!("open: {e}"))?;
            let mut z = zip::ZipArchive::new(f).map_err(|e| format!("invalid zip: {e}"))?;
            for idx in 0..z.len() {
                let mut rf = z.by_index(idx).map_err(|e| e.to_string())?;
                let name = normalize_name(rf.name());
                let Some(name) = name else { continue };
                if rf.is_dir() || rf.size() > MAX_ICON_BYTES.max(MAX_MANIFEST_BYTES) {
                    continue;
                }
                let mut b = Vec::new();
                rf.read_to_end(&mut b).map_err(|e| e.to_string())?;
                total += b.len() as u64;
                if total > MAX_TOTAL_BYTES {
                    return Err("total size exceeds cap".into());
                }
                map.insert(name, b);
                if map.len() > MAX_ENTRIES {
                    return Err("too many entries".into());
                }
            }
        }
        Source::Tar(path) => {
            let f = std::fs::File::open(&path).map_err(|e| format!("open: {e}"))?;
            read_tar(BufReader::new(f), &mut map, &mut total)?;
        }
        Source::TarGz(path) => {
            let f = std::fs::File::open(&path).map_err(|e| format!("open: {e}"))?;
            let dec = flate2::read::MultiGzDecoder::new(BufReader::new(f));
            read_tar(dec, &mut map, &mut total)?;
        }
    }
    if !map.contains_key("manifest.json") {
        return Err("pack is missing manifest.json".into());
    }
    Ok(map)
}

fn safe_rel(file: &str) -> bool {
    let p = Path::new(file);
    !p.is_absolute() && !file.contains("..") && p.components().count() > 0
}

fn normalize_name(raw: &str) -> Option<String> {
    let t = raw.trim_start_matches("./").replace('\\', "/");
    if t.is_empty() || t.starts_with('/') || t.split('/').any(|c| c == "..") {
        return None;
    }
    Some(t)
}

fn read_capped_file(p: &Path, cap: u64) -> Result<Vec<u8>, std::io::Error> {
    let f = std::fs::File::open(p)?;
    let mut rf = f.take(cap + 1);
    let mut b = Vec::new();
    rf.read_to_end(&mut b)?;
    if b.len() as u64 > cap {
        return Err(std::io::Error::new(std::io::ErrorKind::Other, "size cap exceeded"));
    }
    Ok(b)
}

/// Minimal POSIX/GNU tar reader over any stream.
fn read_tar<R: Read>(
    mut src: R,
    map: &mut BTreeMap<String, Vec<u8>>,
    total: &mut u64,
) -> Result<(), String> {
    let mut hdr = [0u8; 512];
    let mut pending: Option<String> = None;
    loop {
        let mut filled = 0usize;
        while filled < 512 {
            match src.read(&mut hdr[filled..512]).map_err(|e| e.to_string())? {
                0 => break,
                n => filled += n,
            }
        }
        if filled == 0 {
            break; // clean EOF
        }
        if filled < 512 {
            return Err("truncated tar header".into());
        }
        if hdr.iter().all(|&b| b == 0) {
            break; // end-of-archive
        }
        let name = match pending.take() {
            Some(n) => n,
            None => {
                let raw = cstr(&hdr[0..100]);
                // ustar prefix field extends short names
                if &hdr[257..263] == b"ustar\0" {
                    let pre = cstr(&hdr[345..500]);
                    if pre.is_empty() {
                        raw
                    } else {
                        format!("{}/{}", pre, raw)
                    }
                } else {
                    raw
                }
            }
        };
        let size = octal_u64(&hdr[124..136]);
        if size > MAX_ICON_BYTES * 2 {
            return Err("tar member too large".into());
        }
        let typeflag = hdr[156];
        let mut data = vec![0u8; size as usize];
        let mut done = 0usize;
        while done < size as usize {
            let n = src
                .read(&mut data[done..])
                .map_err(|e| format!("tar data read: {e}"))?;
            if n == 0 {
                return Err("truncated tar member".into());
            }
            done += n;
        }
        let pad = (512 - (size as usize % 512)) % 512;
        if pad > 0 {
            let mut sink = [0u8; 512];
            let mut left = pad;
            while left > 0 {
                let n = src.read(&mut sink[..left]).map_err(|e| e.to_string())?;
                if n == 0 {
                    return Err("truncated tar padding".into());
                }
                left -= n;
            }
        }
        match typeflag {
            b'L' => {
                pending = Some(String::from_utf8_lossy(&data).trim_end_matches('\0').to_string());
                continue;
            }
            b'0' | b'\0' => {
                let name = match normalize_name(&name) {
                    Some(n) => n,
                    None => continue,
                };
                *total += data.len() as u64;
                if *total > MAX_TOTAL_BYTES {
                    return Err("total size exceeds cap".into());
                }
                map.insert(name, data);
                if map.len() > MAX_ENTRIES {
                    return Err("too many entries".into());
                }
            }
            _ => {} // dirs, pax headers, symlinks, etc.
        }
    }
    Ok(())
}

fn cstr(b: &[u8]) -> String {
    let end = b.iter().position(|&c| c == 0).unwrap_or(b.len());
    String::from_utf8_lossy(&b[..end]).into_owned()
}

fn octal_u64(b: &[u8]) -> u64 {
    let s = String::from_utf8_lossy(b);
    u64::from_str_radix(s.trim_matches(|c: char| c == '\0' || c == ' '), 8).unwrap_or(0)
}

/// Manifest-first emission from an archive/directory carrier.
fn emit_from_source(src: Source, w: &mut impl Write) -> Result<(), String> {
    let map = load_entries(src)?;
    emit_from_map(map, w)
}

fn emit_from_map(map: BTreeMap<String, Vec<u8>>, w: &mut impl Write) -> Result<(), String> {
    let mf_bytes = map.get("manifest.json").cloned().unwrap_or_default();
    let mf: serde_json::Value =
        serde_json::from_slice(mf_bytes.split_at(mf_bytes.len().min(MAX_MANIFEST_BYTES as usize)).0)
            .map_err(|e| format!("manifest.json: {e}"))?;
    let entries = mf
        .get("entries")
        .and_then(|v| v.as_object())
        .ok_or("manifest.json: missing \"entries\"")?;

    writeln!(w, "{}", serde_json::json!({"event":"manifest","entries":entries})).map_err(|e| e.to_string())?;

    let mut missing = 0usize;
    let mut sent = 0usize;
    for (bundle, meta) in entries {
        let Some(file) = meta.get("file").and_then(|v| v.as_str()) else {
            missing += 1;
            continue;
        };
        let key = match normalize_name(file) {
            Some(k) if safe_rel(&k) => k,
            _ => {
                missing += 1;
                continue;
            }
        };
        let Some(bytes) = map.get(&key) else {
            missing += 1;
            continue;
        };
        if bytes.is_empty() || (bytes.len() as u64) > MAX_ICON_BYTES {
            missing += 1;
            continue;
        }
        // sha256 from manifest is the pack's promise: enforce it here too.
        if let Some(expect) = meta.get("sha256").and_then(|v| v.as_str()) {
            let got = format!("{:x}", Sha256::digest(bytes));
            if !got.eq_ignore_ascii_case(expect) {
                eprintln!("foxpack: sha256 mismatch for {bundle}");
                missing += 1;
                continue;
            }
        }
        let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
        writeln!(
            w,
            "{}",
            serde_json::json!({"event":"icon","bundle":bundle,"data":b64})
        )
        .map_err(|e| e.to_string())?;
        sent += 1;
    }

    if let Some(bl) = map.get("blacklist.json") {
        if let Ok(v) = serde_json::from_slice::<serde_json::Value>(bl) {
            writeln!(w, "{}", serde_json::json!({"event":"blacklist","map":v})).map_err(|e| e.to_string())?;
        }
    }
    writeln!(
        w,
        "{}",
        serde_json::json!({"event":"done","total":entries.len(),"sent":sent,"missing_files":missing})
    )
    .map_err(|e| e.to_string())?;
    Ok(())
}

/// Executable pack adapter. The pack binary must support:
///   <pack> --foxpack-list   -> JSONL {"bundle":..,"sha256"?:..,"mime"?:..,"app_name"?:..}
///   <pack> --foxpack-get <bundle> -> raw icon bytes on stdout
fn emit_from_exec(
    pack: &Path,
    sandbox: &str,
    sandbox_bin: &str,
    extra_args: &[String],
    extra_env: &[(String, String)],
    w: &mut impl Write,
) -> Result<(), String> {
    let abs = pack.absolutize()?;
    let use_sandbox = match sandbox {
        "off" => false,
        _ => which(sandbox_bin),
    };
    if sandbox == "on" && !use_sandbox {
        return Err(format!("sandbox required but {sandbox_bin} not found"));
    }
    if use_sandbox {
        eprintln!("foxpack: executing pack under {sandbox_bin} (read-only bind, no net)");
    } else {
        eprintln!("foxpack: WARNING — executing pack WITHOUT sandbox");
    }

    let mk = |args: &[&str]| -> Command {
        if use_sandbox {
            let mut c = Command::new(sandbox_bin);
            c.args([
                "--die-with-parent",
                "--unshare-all",
                "--clearenv",
                "--setenv",
                "PATH",
                "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "--setenv",
                "HOME",
                "/tmp",
            ]);
            // bwrap runs --clearenv; forward explicit vars via --setenv
            // (must appear before the final "--" command separator).
            for (k, v) in extra_env {
                c.args(["--setenv", k, v]);
            }
            c.args(["--ro-bind"]);
            c.arg(&abs);
            c.arg("/pack");
            for d in ["/usr", "/bin", "/lib", "/lib64", "/etc"] {
                if Path::new(d).exists() {
                    c.args(["--ro-bind", d, d]);
                }
            }
            c.args(["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--", "/pack"]);
            c.args(args);
            c.args(extra_args);
            c
        } else {
            let mut c = Command::new(&abs);
            c.args(args);
            c.args(extra_args);
            for (k, v) in extra_env {
                c.env(k, v);
            }
            c
        }
    };

    let list_raw = run_capped(&mut mk(&["--foxpack-list"]))?;
    let list = String::from_utf8_lossy(&list_raw);
    let mut meta_map: serde_json::Map<String, serde_json::Value> = serde_json::Map::new();
    for line in list.lines().map(str::trim) {
        if line.is_empty() || !line.starts_with('{') {
            continue;
        }
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(line) {
            if let Some(b) = v.get("bundle").and_then(|x| x.as_str()) {
                let mut m = v.as_object().cloned().unwrap_or_default();
                m.entry("file").or_insert_with(|| serde_json::json!(format!("exec:{b}")));
                meta_map.insert(b.to_string(), serde_json::Value::Object(m));
            }
        }
        if meta_map.len() >= MAX_ENTRIES {
            break;
        }
    }
    if meta_map.is_empty() {
        return Err("executable pack returned no --foxpack-list entries".into());
    }
    writeln!(
        w,
        "{}",
        serde_json::json!({"event":"manifest","entries":meta_map})
    )
    .map_err(|e| e.to_string())?;

    let mut sent = 0usize;
    let mut missing = 0usize;
    let total = meta_map.len();
    let bundles: Vec<String> = meta_map.keys().cloned().collect();
    for bundle in bundles {
        let args = ["--foxpack-get", bundle.as_str()];
        match run_capped(&mut mk(&args)) {
            Ok(bytes) if !bytes.is_empty() && (bytes.len() as u64) <= MAX_ICON_BYTES => {
                let b64 = base64::engine::general_purpose::STANDARD.encode(&bytes);
                writeln!(
                    w,
                    "{}",
                    serde_json::json!({"event":"icon","bundle":bundle,"data":b64})
                )
                .map_err(|e| e.to_string())?;
                sent += 1;
            }
            Ok(_) => missing += 1,
            Err(e) => {
                eprintln!("foxpack: get {bundle}: {e}");
                missing += 1;
            }
        }
    }
    writeln!(
        w,
        "{}",
        serde_json::json!({"event":"done","total":total,"sent":sent,"missing_files":missing})
    )
    .map_err(|e| e.to_string())?;
    Ok(())
}

trait Absolutize {
    fn absolutize(&self) -> Result<PathBuf, String>;
}
impl Absolutize for Path {
    fn absolutize(&self) -> Result<PathBuf, String> {
        let c = std::path::absolute(self).map_err(|e| e.to_string())?;
        Ok(c)
    }
}

fn which(bin: &str) -> bool {
    Command::new(bin)
        .arg("--version")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok()
}

/// Run a command, capture stdout with size caps, enforce a wall-clock timeout.
/// Reads in a worker thread so a hung child can be killed at the deadline
/// instead of blocking the pipe reader.
fn run_capped(cmd: &mut Command) -> Result<Vec<u8>, String> {
    cmd.stdout(Stdio::piped()).stderr(Stdio::inherit());
    let mut child = cmd.spawn().map_err(|e| format!("spawn: {e}"))?;
    let pid = child.id();
    let mut out_pipe = child.stdout.take().ok_or("no stdout")?;

    let (tx, rx) = std::sync::mpsc::channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut buf = Vec::new();
        let mut chunk = [0u8; 64 * 1024];
        loop {
            match out_pipe.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    buf.extend_from_slice(&chunk[..n]);
                    if buf.len() as u64 > MAX_TOTAL_BYTES {
                        buf.truncate(MAX_TOTAL_BYTES as usize + 1);
                        break;
                    }
                }
                Err(_) => {
                    buf.clear();
                    buf.push(0xFF); // poison: read error
                    break;
                }
            }
        }
        let _ = tx.send(buf);
    });

    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(EXEC_TIMEOUT_MS);
    let buf = loop {
        let now = std::time::Instant::now();
        if now >= deadline {
            kill_child(pid);
            let _ = child.wait();
            return Err(format!("pack timed out after {EXEC_TIMEOUT_MS} ms"));
        }
        match rx.recv_timeout(deadline - now) {
            Ok(b) => break b,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                kill_child(pid);
                let _ = child.wait();
                return Err("reader thread died".into());
            }
        }
    };
    let status = child.wait().map_err(|e| e.to_string())?;
    if buf.len() as u64 > MAX_TOTAL_BYTES {
        kill_child(pid);
        return Err("stdout exceeds cap".into());
    }
    if buf.first() == Some(&0xFF) && buf.len() == 1 {
        return Err("stdout read error".into());
    }
    if !status.success() {
        return Err(format!("pack exited with {status}"));
    }
    Ok(buf)
}

fn kill_child(pid: u32) {
    #[cfg(unix)]
    {
        let _ = Command::new("kill").args(["-9", &pid.to_string()]).status();
    }
    #[cfg(windows)]
    {
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/F"])
            .status();
    }
}
