mod budget;
mod discovery;
mod interface;

use std::collections::BTreeMap;
use std::error::Error;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use budget::Budget;
use clap::{Parser, error::ErrorKind};
use m1_core::{Field, Kind, Node};
use m1_typecheck::{Project, intrinsics, parsed::ParsedScript};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

// Only fixed labels reach CI. The underlying error can contain project data.
struct Failure {
    summary: &'static str,
    detail: Box<dyn Error>,
}

fn failure<E: Into<Box<dyn Error>>>(summary: &'static str) -> impl FnOnce(E) -> Failure {
    move |error| Failure {
        summary,
        detail: error.into(),
    }
}

/// Count CAN receive sites or check a reviewed DBC interface.
#[derive(Parser)]
#[command(bin_name = "can-inventory")]
struct Args {
    /// Path to Project.m1prj
    #[arg(long)]
    project: PathBuf,
    /// Check source counts against a TOML budget for Project TargetHardware
    #[arg(long, value_name = "PATH")]
    budget: Option<PathBuf>,
    /// Compare the project's DBC frames and signals with a reviewed TOML manifest
    #[arg(long, value_name = "PATH", conflicts_with = "budget")]
    interface: Option<PathBuf>,
    /// Create a new interface manifest locally for review. Never overwrite a file
    #[arg(long, requires = "interface", conflicts_with = "budget")]
    record: bool,
    /// Treat reaching a warning threshold as a failed check
    #[arg(long, requires = "budget", conflicts_with = "interface")]
    fail_on_warning: bool,
    /// Print local paths, source expressions and DBC message identities
    #[arg(long)]
    details: bool,
}

fn receive_method(call: Node<'_>) -> Option<&str> {
    let function = call.child_by_field(Field::Function)?;
    let method = function.child_by_field(Field::Property)?.text();
    if !method.starts_with("RxOpen") {
        return None;
    }
    let object = function.child_by_field(Field::Object)?;
    let is_can = object.text() == "CanComms"
        || (object.child_by_field(Field::Object)?.text() == "Library"
            && object.child_by_field(Field::Property)?.text() == "CanComms");
    if !is_can {
        return None;
    }
    let overloads = intrinsics::get().library_overloads("CanComms", method);
    (!overloads.is_empty()).then_some(method)
}

#[derive(Default)]
struct Counts {
    opens: usize,
    buffered: usize,
    unresolved: usize,
    rx: usize,
    unknown_direction: usize,
}

#[derive(Default)]
struct Inventory {
    total: Counts,
    buses: BTreeMap<u64, Counts>,
    unassigned: Counts,
    unknown_id: usize,
}

impl Inventory {
    fn record(&mut self, bus: Option<u64>, add: impl Fn(&mut Counts)) {
        add(&mut self.total);
        match bus {
            Some(bus) => add(self.buses.entry(bus).or_default()),
            None => add(&mut self.unassigned),
        }
    }
}

// Number nodes can also contain floats or build-time interpolation.
fn integer(node: &Node<'_>) -> Option<u64> {
    if node.kind() != Kind::Number {
        return None;
    }
    integer_text(node.text())
}

fn integer_text(text: &str) -> Option<u64> {
    let text = text.trim_end_matches(['u', 'U']);
    if let Some(hex) = text.strip_prefix("0x").or_else(|| text.strip_prefix("0X")) {
        u64::from_str_radix(hex, 16).ok()
    } else {
        text.parse().ok()
    }
}

fn report_opens(scripts: &[ParsedScript], details: bool, inventory: &mut Inventory) {
    for script in scripts {
        let nodes = script.cst.root().descendants();
        for call in nodes.filter(|n| n.kind() == Kind::CallExpression) {
            let Some(method) = receive_method(call) else {
                continue;
            };
            let values: Vec<_> = call
                .child_by_field(Field::Arguments)
                .into_iter()
                .flat_map(|args| args.named_child_nodes())
                .filter(|n| !n.is_comment())
                .collect();
            // Two-argument buffered opens defer filtering to RxFindMessage.
            let bus = values.first().and_then(integer);
            let literal = matches!(values.as_slice(), [_, id, mask, _]
                if bus.is_some() && integer(id).is_some() && integer(mask).is_some());
            inventory.record(bus, |counts| {
                counts.opens += 1;
                counts.buffered += usize::from(method.ends_with("Buffered"));
                counts.unresolved += usize::from(!literal);
            });
            if details {
                let pos = call.range().start;
                let (line, column) = (pos.line + 1, pos.column + 1);
                println!("{:?}:{line}:{column} {:?}", script.name, call.text());
            }
        }
    }
    let Counts {
        opens,
        buffered,
        unresolved,
        ..
    } = inventory.total;
    println!("Receive-open call sites     {opens}");
    println!("  Buffered                  {buffered}");
    println!("  Unresolved bus or filter  {unresolved}");
}

fn report_dbcs(messages: &[m1_can::CanMessageDto], args: &Args, inventory: &mut Inventory) {
    for message in messages {
        // m1-can can mistake a local shadow for a same-named project constant.
        // Only a literal bus can establish the scope of a budget.
        let bus = if args.budget.is_some() {
            message.bus.as_deref().and_then(integer_text)
        } else {
            message.bus_value.and_then(|bus| bus.try_into().ok())
        };
        match message.direction.as_deref() {
            Some("TX") => continue,
            Some("RX") => inventory.record(bus, |counts| counts.rx += 1),
            _ => {
                inventory.record(bus, |counts| counts.unknown_direction += 1);
                if args.details {
                    println!("DBC direction unknown {:?}", message.path);
                }
                continue;
            }
        }
        inventory.unknown_id += usize::from(message.can_id.is_none());
        if args.details {
            let bus = bus
                .map(|n| n.to_string())
                .unwrap_or_else(|| "unknown".into());
            let id = message.can_id_hex.as_deref().unwrap_or("unknown");
            let format = if message.extended {
                "extended"
            } else {
                "standard"
            };
            println!("DBC RX {:?}  bus={bus}  {format} id={id}", message.path);
        }
    }
    let Counts {
        rx,
        unknown_direction,
        ..
    } = inventory.total;
    let unknown_bus = inventory.unassigned.rx;
    let unknown_id = inventory.unknown_id;
    println!("DBC RX definitions          {rx}");
    println!("  Unknown bus               {unknown_bus}");
    println!("  Unknown ID                {unknown_id}");
    println!("DBC direction unknown       {unknown_direction}");
}

fn read_project(args: &Args) -> Result<String> {
    if (args.budget.is_some() || args.interface.is_some())
        && !args.project.symlink_metadata()?.is_file()
    {
        return Err("expected a regular project file".into());
    }
    Ok(m1_workspace::read_motec_xml(&args.project)?)
}

fn parse_scripts(root: &Path, files: &[PathBuf]) -> Result<Vec<ParsedScript>> {
    let mut scripts = Vec::new();
    for path in files {
        let name = path.strip_prefix(root)?.to_string_lossy().into_owned();
        let source = m1_workspace::read_text(path).map_err(|e| format!("{name:?}: {e}"))?;
        scripts.push(ParsedScript {
            name,
            cst: m1_core::parse(&source),
        });
    }
    Ok(scripts)
}

fn scan(
    args: &Args,
    root: &Path,
    xml: &str,
    files: &[PathBuf],
    dbcs: &[PathBuf],
) -> Result<Inventory> {
    let mut project = Project::from_xml(xml)?;
    for path in dbcs {
        let name = path.strip_prefix(root)?.to_string_lossy();
        project
            .augment_dbc(path, &name)
            .map_err(|e| format!("{name:?}: {e}"))?;
    }
    let scripts = parse_scripts(root, files)?;

    // Zero requests every message. Both passes use the same parsed scripts.
    let can = m1_can::inspect_loaded(&project, &scripts, None, 0);
    if let Some(skip) = can.skipped_scripts.first() {
        return Err(format!("{:?}: {}", skip.script, skip.reason).into());
    }
    println!("Scripts scanned             {}", scripts.len());
    println!("DBC files scanned           {}", dbcs.len());
    let mut inventory = Inventory::default();
    report_opens(&scripts, args.details, &mut inventory);
    report_dbcs(&can.messages, args, &mut inventory);
    println!("Source counts only. ECU resource use is unknown.");
    Ok(inventory)
}

fn inventory(args: &Args) -> std::result::Result<ExitCode, Failure> {
    let root = args
        .project
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let xml = read_project(args).map_err(failure("cannot read project file"))?;
    if let Some(path) = &args.interface {
        return interface::run(args, root, &xml, path);
    }
    let (budget, files, dbcs) = if let Some(path) = &args.budget {
        let header =
            discovery::header(&xml).map_err(failure("check project XML and TargetHardware"))?;
        let hardware = header.hardware.as_deref().ok_or_else(|| {
            failure("check project XML and TargetHardware")(
                "missing or invalid Project TargetHardware",
            )
        })?;
        let budget = Budget::load(path, hardware)
            .map_err(failure("cannot read or validate budget TOML"))?
            .ok_or_else(|| Failure {
                summary: "no budget matches TargetHardware",
                detail: format!("{hardware:?}").into(),
            })?;
        if args.details {
            println!("TargetHardware {hardware:?}");
        }
        let (files, dbcs) = discovery::sources(root, &xml, &header)
            .map_err(failure("cannot verify all project scripts and DBC files"))?;
        (Some(budget), files, dbcs)
    } else {
        (
            None,
            m1_workspace::find_scripts(root),
            m1_workspace::find_dbc_files(root),
        )
    };
    let inventory = scan(args, root, &xml, &files, &dbcs)
        .map_err(failure("cannot analyse project, scripts or DBC files"))?;
    Ok(match budget {
        Some(budget) => budget.check(&inventory, args.fail_on_warning, args.details),
        None => ExitCode::SUCCESS,
    })
}

fn main() -> ExitCode {
    let args = match Args::try_parse() {
        Ok(args) => args,
        Err(error) if error.kind() == ErrorKind::DisplayHelp => error.exit(),
        Err(_) => {
            eprintln!("Invalid arguments. See can-inventory --help.");
            return ExitCode::from(2);
        }
    };
    match inventory(&args) {
        Ok(code) => code,
        Err(error) => {
            let check = args.budget.is_some() || args.interface.is_some();
            if args.details {
                eprintln!("Inventory failed: {} ({})", error.summary, error.detail);
            } else if check {
                println!("ERROR {}. Run locally with --details.", error.summary);
            } else {
                eprintln!(
                    "Inventory failed: {}. Run locally with --details.",
                    error.summary
                );
            }
            if check {
                ExitCode::from(2)
            } else {
                ExitCode::FAILURE
            }
        }
    }
}
