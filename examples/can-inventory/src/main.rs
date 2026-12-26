use std::error::Error;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use m1_core::{Field, Kind, Node};
use m1_typecheck::{Project, intrinsics, parsed::ParsedScript};

/// Count CAN receive-open call sites and DBC RX definitions in source.
#[derive(Parser)]
struct Args {
    /// Path to Project.m1prj
    #[arg(long)]
    project: PathBuf,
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

fn report_opens(scripts: &[ParsedScript], details: bool) {
    let (mut opens, mut buffered, mut unresolved) = (0, 0, 0);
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
            let literal = matches!(values.as_slice(), [bus, id, mask, _]
                if [bus, id, mask].iter().all(|n| n.kind() == Kind::Number));
            opens += 1;
            buffered += usize::from(method.ends_with("Buffered"));
            unresolved += usize::from(!literal);
            if details {
                let pos = call.range().start;
                let (line, column) = (pos.line + 1, pos.column + 1);
                println!("{:?}:{line}:{column} {:?}", script.name, call.text());
            }
        }
    }
    println!("Receive-open call sites     {opens}");
    println!("  Buffered                  {buffered}");
    println!("  Unresolved bus or filter  {unresolved}");
}

fn report_dbcs(messages: &[m1_can::CanMessageDto], details: bool) {
    let (mut rx, mut unknown_direction, mut unknown_bus, mut unknown_id) = (0, 0, 0, 0);
    for message in messages {
        if message.direction.as_deref() != Some("RX") {
            unknown_direction += usize::from(message.direction.is_none());
            continue;
        }
        rx += 1;
        unknown_bus += usize::from(message.bus_value.is_none());
        unknown_id += usize::from(message.can_id.is_none());
        if details {
            let bus = message
                .bus_value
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
    println!("DBC RX definitions          {rx}");
    println!("  Unknown bus               {unknown_bus}");
    println!("  Unknown ID                {unknown_id}");
    println!("DBC direction unknown       {unknown_direction}");
}

fn inventory(args: &Args) -> Result<(), Box<dyn Error>> {
    let root = args.project.parent().ok_or("expected a project file")?;
    let mut project = Project::from_xml(&m1_workspace::read_motec_xml(&args.project)?)?;
    let dbcs = m1_workspace::find_dbc_files(root);
    for path in &dbcs {
        let name = path.strip_prefix(root)?.to_string_lossy();
        project
            .augment_dbc(path, &name)
            .map_err(|e| format!("{name:?}: {e}"))?;
    }
    let mut scripts = Vec::new();
    for path in m1_workspace::find_scripts(root) {
        let name = path.strip_prefix(root)?.to_string_lossy().into_owned();
        let source = m1_workspace::read_text(&path).map_err(|e| format!("{name:?}: {e}"))?;
        scripts.push(ParsedScript {
            name,
            cst: m1_core::parse(&source),
        });
    }

    // Zero requests every message. Both passes use the same parsed scripts.
    let can = m1_can::inspect_loaded(&project, &scripts, None, 0);
    if let Some(skip) = can.skipped_scripts.first() {
        return Err(format!("{:?}: {}", skip.script, skip.reason).into());
    }
    println!("Scripts scanned             {}", scripts.len());
    println!("DBC files scanned           {}", dbcs.len());
    report_opens(&scripts, args.details);
    report_dbcs(&can.messages, args.details);
    println!("Source counts only. ECU resource use is unknown.");
    Ok(())
}

fn main() -> ExitCode {
    let args = Args::parse();
    if let Err(error) = inventory(&args) {
        if args.details {
            eprintln!("Inventory failed: {error}");
        } else {
            eprintln!("Inventory failed. Run locally with --details to see the error.");
        }
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
