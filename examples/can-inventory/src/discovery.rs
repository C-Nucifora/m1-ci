use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use m1_workspace::{DBC_EXT, SCRIPT_EXT};
use roxmltree::Document;

use crate::Result;

pub struct Header {
    pub hardware: Option<String>,
    scripts: Vec<PathBuf>,
}

pub fn header(xml: &str) -> Result<Header> {
    let doc = Document::parse(xml)?;
    let root = doc.root_element();
    // A revision history can contain more Project elements. Only the direct
    // project header selects the target for the current build.
    let project = if root.has_tag_name("Project") {
        root
    } else if root.has_tag_name("MoTeCM1BuildSession") {
        let mut projects = root.children().filter(|n| n.has_tag_name("Project"));
        let project = projects.next().ok_or("missing Project")?;
        if projects.next().is_some() {
            return Err("expected exactly one direct Project".into());
        }
        project
    } else {
        return Err("invalid project document".into());
    };
    let mut scripts = Vec::new();
    for component in project
        .descendants()
        .filter(|n| n.has_tag_name("Component"))
    {
        let class = component.attribute("Classname").unwrap_or("");
        let script = class.contains("FuncUser") || class.contains("MethodUser");
        if (script || class == "BuiltIn.CAN.DBC")
            && component
                .attribute("Name")
                .is_none_or(|name| name.trim().is_empty())
        {
            return Err("unnamed project script or DBC module".into());
        }
        // Inherited methods may have no backing file. Require only explicit
        // filenames. The directory walk still counts every script on disk.
        if script && let Some(name) = component.attribute("Filename") {
            if name.trim().is_empty() {
                return Err("empty project script filename".into());
            }
            scripts.push(PathBuf::from(name.replace('\\', "/")));
        }
    }
    let hardware = project
        .attribute("TargetHardware")
        .filter(|s| !s.is_empty() && s.trim() == *s)
        .map(str::to_owned);
    Ok(Header { hardware, scripts })
}

// The ordinary workspace walk silently skips unreadable or deep directories.
// Both checks need every file, including unreferenced sources.
pub fn paths(root: &Path, header: &Header) -> Result<(Vec<PathBuf>, Vec<PathBuf>)> {
    let mut dirs = vec![root.to_owned()];
    let mut scripts = Vec::new();
    let mut dbcs = Vec::new();
    while let Some(dir) = dirs.pop() {
        for entry in fs::read_dir(&dir)? {
            let entry = entry?;
            // Git metadata can contain local hooks and other symlinks.
            if entry.file_name() == ".git" {
                continue;
            }
            let kind = entry.file_type()?;
            let path = entry.path();
            if kind.is_symlink() {
                return Err(format!("cannot verify symlink {path:?}").into());
            }
            if kind.is_dir() {
                dirs.push(path);
                continue;
            }
            let Some(ext) = path.extension() else {
                continue;
            };
            let files = if ext.eq_ignore_ascii_case(SCRIPT_EXT) {
                &mut scripts
            } else if ext.eq_ignore_ascii_case(DBC_EXT) {
                &mut dbcs
            } else {
                continue;
            };
            if !kind.is_file() {
                return Err(format!("not a regular source file: {path:?}").into());
            }
            files.push(path);
        }
    }
    scripts.sort();
    dbcs.sort();
    let names: HashSet<_> = scripts.iter().filter_map(|path| path.file_name()).collect();
    for filename in &header.scripts {
        let found = if filename.components().count() == 1 {
            names.contains(filename.as_os_str())
        } else {
            scripts.iter().any(|path| path.ends_with(filename))
        };
        if !found {
            return Err(format!("missing project script {filename:?}").into());
        }
    }
    Ok((scripts, dbcs))
}

pub fn sources(root: &Path, xml: &str, header: &Header) -> Result<(Vec<PathBuf>, Vec<PathBuf>)> {
    let (scripts, dbcs) = paths(root, header)?;
    let mut modules = HashSet::new();
    for path in &dbcs {
        let dbc = m1_workspace::read_motec_xml(path)?;
        let doc = Document::parse(&dbc)?;
        let mut found = false;
        for component in doc.descendants().filter(|n| n.has_tag_name("Component")) {
            let class = component.attribute("Classname");
            if !matches!(class, Some("BuiltIn.CAN.DBC" | "BuiltIn.CAN.Message")) {
                continue;
            }
            let name = component
                .attribute("Name")
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(|| format!("unnamed DBC component in {path:?}"))?;
            if class == Some("BuiltIn.CAN.DBC") {
                found = true;
                modules.insert(name.to_owned());
            }
        }
        if !found {
            return Err(format!("missing DBC module in {path:?}").into());
        }
    }
    for dbc in m1_project::dbc_modules(xml)? {
        if !modules.contains(&dbc.module) {
            return Err(format!("missing project DBC {:?}", dbc.module).into());
        }
    }
    Ok((scripts, dbcs))
}
