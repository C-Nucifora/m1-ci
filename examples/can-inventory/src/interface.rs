use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::process::ExitCode;

use m1_can::{CanDbcSource, CanDirection, CanEndian, CanFrameFormat, CanRuntimeModel};
use m1_core::{Field, Kind};
use m1_typecheck::{Project, parsed::ParsedScript, types::primitive_type};
use roxmltree::Document;
use serde::{Deserialize, Serialize};

use crate::{Args, Failure, Result, discovery, failure, integer_text, parse_scripts};

const VERSION: u32 = 1;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    version: u32,
    frames: BTreeMap<String, Frame>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Frame {
    bus: u64,
    format: String,
    frame_id: u32,
    dlc: u8,
    direction: String,
    signals: BTreeMap<String, Signal>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Signal {
    start_bit: u16,
    width: u16,
    endian: String,
    raw_type: String,
    signed: bool,
    scale: f64,
    offset: f64,
}

// The pinned model matches the callee text exactly and reads the first
// argument. Reject additional arguments and calls it could have missed.
fn check_init_calls(model: &CanRuntimeModel, scripts: &[ParsedScript]) -> Result<()> {
    let callees: BTreeSet<_> = model
        .modules
        .iter()
        .flat_map(|m| &m.aliases)
        .map(|alias| format!("{alias}.Init"))
        .collect();
    for script in scripts {
        let calls = script
            .cst
            .root()
            .descendants()
            .filter(|n| n.kind() == Kind::CallExpression);
        for call in calls {
            let Some(function) = call.child_by_field(Field::Function) else {
                continue;
            };
            if function
                .child_by_field(Field::Property)
                .is_none_or(|p| p.text() != "Init")
            {
                continue;
            }
            let name = function
                .descendants()
                .filter(|n| n.kind() == Kind::Identifier)
                .map(|n| n.text().split_whitespace().collect::<Vec<_>>().join(" "))
                .collect::<Vec<_>>()
                .join(".");
            if !name.starts_with("DBC.") && !callees.contains(&name) {
                continue;
            }
            let argc = call
                .child_by_field(Field::Arguments)
                .into_iter()
                .flat_map(|args| args.named_child_nodes())
                .filter(|n| !n.is_comment())
                .count();
            if argc != 1 || !callees.contains(function.text()) {
                return Err(format!(
                    "{:?}: unverified DBC Init call {:?}",
                    script.name,
                    call.text()
                )
                .into());
            }
        }
    }
    Ok(())
}

fn snapshot(root: &Path, xml: &str) -> Result<CanRuntimeModel> {
    let header = discovery::header(xml)?;
    let (files, dbcs) = discovery::paths(root, &header)?;
    let project = Project::from_xml(xml)?;
    let scripts = parse_scripts(root, &files)?;

    // Project::augment_dbc would reopen each file. Give m1-can one snapshot
    // and let it check the project registrations against those exact bytes.
    let mut bytes = Vec::new();
    let mut declarations = 0;
    for path in &dbcs {
        let content = fs::read(path).map_err(|e| format!("{path:?}: {e}"))?;
        // The export parser can omit a frame without a CANId, or a VECTOR
        // container. An incomplete model cannot establish compatibility.
        let text = m1_workspace::decode(content.clone());
        let doc = Document::parse(&text)?;
        for component in doc.descendants().filter(|n| n.has_tag_name("Component")) {
            if matches!(
                component.attribute("Classname"),
                Some("BuiltIn.CAN.Message" | "BuiltIn.CAN.Signal")
            ) {
                if component
                    .children()
                    .filter(|n| n.has_tag_name("Props"))
                    .count()
                    != 1
                {
                    return Err(format!("missing or ambiguous CAN properties in {path:?}").into());
                }
                declarations += 1;
            }
        }
        bytes.push(content);
    }
    let sources: Vec<_> = dbcs
        .iter()
        .zip(&bytes)
        .map(|(path, bytes)| {
            let path = path
                .strip_prefix(root)?
                .to_str()
                .ok_or("invalid source path")?;
            Ok(CanDbcSource { path, bytes })
        })
        .collect::<Result<_>>()?;
    let model = m1_can::runtime_model_loaded(&project, &scripts, &sources)?;
    if let Some(skip) = model.skipped_scripts.first() {
        return Err(format!("{:?}: {}", skip.script, skip.reason).into());
    }
    check_init_calls(&model, &scripts)?;
    let loaded = model
        .modules
        .iter()
        .flat_map(|m| &m.messages)
        .map(|frame| 1 + frame.signals.len())
        .sum::<usize>();
    if loaded != declarations {
        return Err("some CAN declarations were skipped. Check CANId and parent names".into());
    }
    Ok(model)
}

impl Manifest {
    fn from_model(model: CanRuntimeModel) -> std::result::Result<Self, Failure> {
        let mut frames = BTreeMap::new();
        for module in model.modules {
            // m1-can agrees on one Init argument across all aliases. A local
            // variable can shadow a project constant, so require a literal.
            let bus = module
                .bus
                .as_deref()
                .and_then(integer_text)
                .ok_or_else(|| {
                    failure("each DBC needs one agreed literal Init bus")(format!(
                        "{:?}: {} {:?}",
                        module.path, module.bus_kind, module.bus
                    ))
                })?;
            for frame in module.messages {
                let direction = match frame.direction {
                    Some(CanDirection::Rx) => "RX",
                    Some(CanDirection::Tx) => "TX",
                    None => {
                        return Err(failure("each frame needs an RX or TX direction")(
                            frame.path,
                        ));
                    }
                };
                let format = match frame.format {
                    CanFrameFormat::Standard => "standard",
                    CanFrameFormat::Extended => "extended",
                };
                let mut signals = BTreeMap::new();
                for signal in frame.signals {
                    let endian = match signal.endian {
                        CanEndian::Little => "little",
                        CanEndian::Big => "big",
                    };
                    // The runtime model validates the exact parent of each signal.
                    let name = signal.path.rsplit('.').next().unwrap();
                    signals.insert(
                        name.to_owned(),
                        Signal {
                            start_bit: signal.start_bit,
                            width: signal.width,
                            endian: endian.into(),
                            raw_type: signal.raw_type,
                            signed: signal.signed,
                            scale: signal.scale,
                            offset: signal.offset,
                        },
                    );
                }
                frames.insert(
                    frame.path,
                    Frame {
                        bus,
                        format: format.into(),
                        frame_id: frame.frame_id,
                        dlc: frame.dlc,
                        direction: direction.into(),
                        signals,
                    },
                );
            }
        }
        Ok(Self {
            version: VERSION,
            frames,
        })
    }

    fn validate(&self) -> Result<()> {
        if self.version != VERSION {
            return Err(format!("unsupported CAN interface version {}", self.version).into());
        }
        for (name, frame) in &self.frames {
            let max_id = match frame.format.as_str() {
                "standard" => 0x7ff,
                "extended" => 0x1fff_ffff,
                _ => return Err(format!("unknown frame format for {name:?}").into()),
            };
            if !name.contains('.')
                || name.split('.').any(|s| s.trim().is_empty())
                || frame.frame_id > max_id
                || !matches!(frame.direction.as_str(), "RX" | "TX")
            {
                return Err(format!("invalid CAN frame {name:?}").into());
            }
            for (label, signal) in &frame.signals {
                if label.trim().is_empty()
                    || label.contains('.')
                    || signal.width == 0
                    || !matches!(signal.endian.as_str(), "little" | "big")
                    || primitive_type(&signal.raw_type).is_none()
                    || signal.signed != signal.raw_type.starts_with('s')
                    || !signal.scale.is_finite()
                    || !signal.offset.is_finite()
                {
                    return Err(format!("invalid CAN signal {name:?}.{label:?}").into());
                }
            }
        }
        Ok(())
    }

    fn load(path: &Path) -> Result<Self> {
        if !path.symlink_metadata()?.is_file() {
            return Err("expected a regular interface file".into());
        }
        // Serde also accepts positional arrays for structs. A reviewable
        // interface requires named fields, even for inline tables.
        let data: toml::Table = toml::from_str(&fs::read_to_string(path)?)?;
        if let Some(frames) = data.get("frames").and_then(toml::Value::as_table) {
            for frame in frames.values() {
                let signals = frame
                    .get("signals")
                    .and_then(toml::Value::as_table)
                    .ok_or("expected a frame with a signals table")?;
                if signals.values().any(|v| !v.is_table()) {
                    return Err("expected a table for each signal".into());
                }
            }
        }
        let manifest: Self = data.try_into()?;
        manifest.validate()?;
        if manifest.frames.is_empty() {
            return Err("expected at least one reviewed frame".into());
        }
        Ok(manifest)
    }

    fn record(&self, path: &Path) -> Result<()> {
        if self.frames.is_empty() {
            return Err("no frames to record".into());
        }
        let text = toml::to_string(self)?;
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        // Like regression references, manifests can contain private project data.
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        options.open(path)?.write_all(text.as_bytes())?;
        Ok(())
    }
}

// Number the union of old and new names. Inserting a name never shifts the
// comparison of two unrelated rows. Only --details reveals names or values.
fn compare<T>(
    scope: &str,
    reviewed: &BTreeMap<String, T>,
    current: &BTreeMap<String, T>,
    details: bool,
    paired: impl Fn(&str, &T, &T) -> bool,
) -> bool {
    let mut changed = false;
    let names: BTreeSet<_> = reviewed.keys().chain(current.keys()).collect();
    for (i, name) in names.into_iter().enumerate() {
        let mut label = format!("{scope} #{}", i + 1);
        if details {
            label.push_str(&format!(" {name:?}"));
        }
        match (reviewed.get(name), current.get(name)) {
            (Some(old), Some(new)) => {
                changed |= paired(&label, old, new);
                continue;
            }
            (Some(_), None) => println!("FAIL {label} removed"),
            (None, Some(_)) => println!("FAIL {label} added"),
            (None, None) => unreachable!(),
        }
        changed = true;
    }
    changed
}

fn drift(reviewed: &Manifest, current: &Manifest, details: bool) -> bool {
    // Field names in shared reports must come from the schema, never TOML.
    macro_rules! changes {
        ($label:ident, $old:ident, $new:ident, $($field:ident),+) => {{
            let mut changed = false;
            $(
                if $old.$field != $new.$field {
                    changed = true;
                    print!("FAIL {} {} changed", $label, stringify!($field));
                    if details {
                        print!(" {:?} -> {:?}", $old.$field, $new.$field);
                    }
                    println!();
                }
            )+
            changed
        }};
    }
    compare(
        "frame",
        &reviewed.frames,
        &current.frames,
        details,
        |frame, old, new| {
            let changed = changes!(frame, old, new, bus, format, frame_id, dlc, direction);
            let signals = compare(
                &format!("{frame} signal"),
                &old.signals,
                &new.signals,
                details,
                |signal, old, new| {
                    changes!(
                        signal, old, new, start_bit, width, endian, raw_type, signed, scale, offset
                    )
                },
            );
            changed || signals
        },
    )
}

pub fn run(
    args: &Args,
    root: &Path,
    xml: &str,
    path: &Path,
) -> std::result::Result<ExitCode, Failure> {
    if args.record
        && ["CI", "GITHUB_ACTIONS", "PRE_COMMIT"]
            .iter()
            .any(|var| env::var_os(var).is_some())
    {
        return Err(failure("recording is local only")(
            "CI, GITHUB_ACTIONS or PRE_COMMIT is set",
        ));
    }
    let model = snapshot(root, xml).map_err(failure(
        "cannot verify the project, scripts and DBC definitions",
    ))?;
    let current = Manifest::from_model(model)?;
    current
        .validate()
        .map_err(failure("invalid CAN frame or signal layout"))?;
    if args.record {
        current.record(path).map_err(failure(
            "cannot record CAN interface. Check frames and use a new path",
        ))?;
        println!("RECORDED CAN interface. Review the new manifest before committing it.");
        return Ok(ExitCode::SUCCESS);
    }
    let reviewed =
        Manifest::load(path).map_err(failure("cannot read or validate CAN interface TOML"))?;
    if drift(&reviewed, &current, args.details) {
        Ok(ExitCode::FAILURE)
    } else {
        println!("PASS CAN interface");
        Ok(ExitCode::SUCCESS)
    }
}
