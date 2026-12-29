use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::process::ExitCode;

use serde::Deserialize;

use crate::{Counts, Inventory, Result};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    targets: BTreeMap<String, Budget>,
}

#[derive(Deserialize)]
pub struct Budget {
    buses: Option<BTreeMap<Bus, Limits>>,
    #[serde(flatten)]
    limits: Limits,
}

#[derive(Deserialize, Eq, Ord, PartialEq, PartialOrd)]
#[serde(try_from = "String")]
struct Bus(u64);

impl TryFrom<String> for Bus {
    type Error = &'static str;

    fn try_from(key: String) -> std::result::Result<Self, Self::Error> {
        key.parse::<u64>()
            .ok()
            .filter(|n| n.to_string() == key)
            .map(Self)
            .ok_or("expected a nonnegative decimal bus number without leading zeros")
    }
}

type Limits = BTreeMap<Metric, Limit>;

#[derive(Clone, Copy, Deserialize, Eq, Ord, PartialEq, PartialOrd)]
#[serde(rename_all = "snake_case")]
enum Metric {
    RawRxOpens,
    BufferedSites,
    UnresolvedFilters,
    DbcRxDefinitions,
}

impl Metric {
    fn read(self, counts: &Counts) -> (&'static str, usize) {
        match self {
            Self::RawRxOpens => ("raw_rx_opens", counts.opens),
            Self::BufferedSites => ("buffered_sites", counts.buffered),
            Self::UnresolvedFilters => ("unresolved_filters", counts.unresolved),
            Self::DbcRxDefinitions => ("dbc_rx_definitions", counts.rx),
        }
    }
}

// Require named fields. Serde's default struct decoder also accepts arrays.
#[derive(Deserialize)]
#[serde(try_from = "BTreeMap<String, usize>")]
struct Limit {
    max: usize,
    warn_at: Option<usize>,
}

impl TryFrom<BTreeMap<String, usize>> for Limit {
    type Error = &'static str;

    fn try_from(mut fields: BTreeMap<String, usize>) -> std::result::Result<Self, Self::Error> {
        let max = fields.remove("max").ok_or("missing max")?;
        let warn_at = fields.remove("warn_at");
        if !fields.is_empty() {
            return Err("expected only max and optional warn_at");
        }
        if warn_at.is_some_and(|warn| warn > max) {
            return Err("warn_at exceeds max");
        }
        Ok(Self { max, warn_at })
    }
}

impl Budget {
    pub fn load(path: &Path, hardware: &str) -> Result<Option<Self>> {
        if !path.metadata()?.is_file() {
            return Err("expected a budget file".into());
        }
        let mut config: Config = toml::from_str(&fs::read_to_string(path)?)?;
        for (name, target) in &config.targets {
            if name.is_empty() || name.trim() != name {
                return Err("invalid target name".into());
            }
            match &target.buses {
                Some(buses) if buses.is_empty() || buses.values().any(Limits::is_empty) => {
                    return Err(format!("empty bus budget for {name:?}").into());
                }
                None if target.limits.is_empty() => {
                    return Err(format!("empty budget for {name:?}").into());
                }
                _ => {}
            }
        }
        Ok(config.targets.remove(hardware))
    }

    pub fn check(&self, inventory: &Inventory, strict: bool, details: bool) -> ExitCode {
        let empty = Counts::default();
        let target = ("target".to_string(), &self.limits, &inventory.total, &empty);
        let buses = self
            .buses
            .iter()
            .flatten()
            .enumerate()
            .map(|(i, (Bus(bus), limits))| {
                let scope = if details {
                    format!("bus {bus}")
                } else {
                    format!("bus #{}", i + 1)
                };
                let counts = inventory.buses.get(bus).unwrap_or(&empty);
                (scope, limits, counts, &inventory.unassigned)
            });
        // Check every scope even if one bus cannot be resolved. An incomplete
        // inventory takes precedence over a threshold violation.
        let mut result = 0_u8;
        for (scope, limits, counts, unknown) in std::iter::once(target).chain(buses) {
            for (&metric, limit) in limits {
                let (name, count) = metric.read(counts);
                if metric.read(unknown).1 != 0 {
                    println!("ERROR {scope} {name} unresolved bus");
                    result = 2;
                    continue;
                }
                if metric == Metric::DbcRxDefinitions
                    && (counts.unknown_direction != 0 || unknown.unknown_direction != 0)
                {
                    println!("ERROR {scope} {name} unknown DBC direction");
                    result = 2;
                    continue;
                }
                let max = limit.max;
                let status = if count > max {
                    result = result.max(1);
                    "FAIL"
                } else if limit.warn_at.is_some_and(|warn| count >= warn) {
                    if strict {
                        result = result.max(1);
                    }
                    "WARN"
                } else {
                    "PASS"
                };
                print!("{status} {scope} {name} count={count} max={max}");
                if let Some(warn) = limit.warn_at {
                    print!(" warn_at={warn}");
                }
                println!();
            }
        }
        ExitCode::from(result)
    }
}
