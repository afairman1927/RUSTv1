/// Process Manager — launches and monitors Python child processes
/// (brain, screener) from within the Tauri application.
use std::collections::HashMap;
use std::process::Stdio;
use std::sync::Arc;

use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::{Child, Command};
use tokio::sync::mpsc;

use crate::config::AthenaConfig;

/// Status of a managed child process.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum ProcessStatus {
    Stopped,
    Starting,
    Running { pid: u32 },
    Failed { error: String },
}

/// A managed Python process.
#[derive(Debug)]
struct ManagedProcess {
    name: String,
    status: ProcessStatus,
    child: Option<Child>,
}

/// Events from managed processes.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum ProcessEvent {
    StatusChanged {
        name: String,
        status: ProcessStatus,
    },
    LogLine {
        name: String,
        line: String,
    },
}

/// Manages Python child processes.
pub struct ProcessManager {
    processes: Arc<RwLock<HashMap<String, ManagedProcess>>>,
    config: AthenaConfig,
    event_tx: mpsc::UnboundedSender<ProcessEvent>,
}

impl ProcessManager {
    pub fn new(config: AthenaConfig, event_tx: mpsc::UnboundedSender<ProcessEvent>) -> Self {
        Self {
            processes: Arc::new(RwLock::new(HashMap::new())),
            config,
            event_tx,
        }
    }

    /// Start the screener Python process.
    pub async fn start_screener(&self) -> Result<(), String> {
        self.start_python_process(
            "screener",
            &self.config.screener_script_path,
            &["--json"],
        )
        .await
    }

    /// Start the brain (live IBKR engine) Python process.
    pub async fn start_brain(&self) -> Result<(), String> {
        self.start_python_process("brain", &self.config.brain_script_path, &[])
            .await
    }

    /// Stop a named process.
    pub async fn stop_process(&self, name: &str) -> Result<(), String> {
        let child = {
            let mut procs = self.processes.write();
            match procs.get_mut(name) {
                Some(proc) => proc.child.take(),
                None => return Err(format!("Process '{}' not found", name)),
            }
        };

        if let Some(mut child) = child {
            if let Some(pid) = child.id() {
                // Windows-specific: Terminate the entire process tree to free UDP sockets
                #[cfg(target_os = "windows")]
                let _ = std::process::Command::new("taskkill")
                    .args(["/F", "/T", "/PID", &pid.to_string()])
                    .output();
                
                // Fallback / standard kill
                let _ = child.kill().await;
            }
            log::info!("[PROC] Killed process '{}' and flushed sockets.", name);
        }

        {
            let mut procs = self.processes.write();
            if let Some(proc) = procs.get_mut(name) {
                proc.status = ProcessStatus::Stopped;
            }
        }

        self.emit(ProcessEvent::StatusChanged {
            name: name.to_string(),
            status: ProcessStatus::Stopped,
        });

        Ok(())
    }

    /// Stop all managed processes.
    pub async fn stop_all(&self) {
        let names: Vec<String> = self.processes.read().keys().cloned().collect();
        for name in names {
            let _ = self.stop_process(&name).await;
        }
    }

    /// Get status of all processes.
    pub fn get_all_status(&self) -> HashMap<String, ProcessStatus> {
        self.processes
            .read()
            .iter()
            .map(|(name, proc)| (name.clone(), proc.status.clone()))
            .collect()
    }

    /// Start a generic Python process and capture its stdout/stderr.
    async fn start_python_process(
        &self,
        name: &str,
        script_path: &str,
        args: &[&str],
    ) -> Result<(), String> {
        // Check if already running
        {
            let procs = self.processes.read();
            if let Some(proc) = procs.get(name) {
                if matches!(proc.status, ProcessStatus::Running { .. }) {
                    return Err(format!("'{}' is already running", name));
                }
            }
        }

        self.emit(ProcessEvent::StatusChanged {
            name: name.to_string(),
            status: ProcessStatus::Starting,
        });

        log::info!("[PROC] Starting '{}': {} {}", name, &self.config.python_path, script_path);

        let mut cmd = Command::new(&self.config.python_path);
        cmd.arg(script_path)
            .args(args)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        match cmd.spawn() {
            Ok(mut child) => {
                let pid = child.id().unwrap_or(0);
                let status = ProcessStatus::Running { pid };

                // Capture stdout in a background task
                if let Some(stdout) = child.stdout.take() {
                    let event_tx = self.event_tx.clone();
                    let proc_name = name.to_string();
                    tokio::spawn(async move {
                        let reader = BufReader::new(stdout);
                        let mut lines = reader.lines();
                        while let Ok(Some(line)) = lines.next_line().await {
                            let _ = event_tx.send(ProcessEvent::LogLine {
                                name: proc_name.clone(),
                                line,
                            });
                        }
                    });
                }

                // Capture stderr
                if let Some(stderr) = child.stderr.take() {
                    let event_tx = self.event_tx.clone();
                    let proc_name = name.to_string();
                    tokio::spawn(async move {
                        let reader = BufReader::new(stderr);
                        let mut lines = reader.lines();
                        while let Ok(Some(line)) = lines.next_line().await {
                            let _ = event_tx.send(ProcessEvent::LogLine {
                                name: proc_name.clone(),
                                line: format!("[stderr] {}", line),
                            });
                        }
                    });
                }

                // Store the process
                {
                    let mut procs = self.processes.write();
                    procs.insert(
                        name.to_string(),
                        ManagedProcess {
                            name: name.to_string(),
                            status: status.clone(),
                            child: Some(child),
                        },
                    );
                }

                self.emit(ProcessEvent::StatusChanged {
                    name: name.to_string(),
                    status,
                });

                // Auto-Restart logic requires taking ownership of child.wait(), skipping for now.

                log::info!("[PROC] '{}' started with PID {}", name, pid);
                Ok(())
            }
            Err(e) => {
                let error = format!("Failed to start '{}': {}", name, e);
                log::error!("[PROC] {}", error);

                {
                    let mut procs = self.processes.write();
                    procs.insert(
                        name.to_string(),
                        ManagedProcess {
                            name: name.to_string(),
                            status: ProcessStatus::Failed {
                                error: error.clone(),
                            },
                            child: None,
                        },
                    );
                }

                self.emit(ProcessEvent::StatusChanged {
                    name: name.to_string(),
                    status: ProcessStatus::Failed {
                        error: error.clone(),
                    },
                });

                Err(error)
            }
        }
    }

    fn emit(&self, event: ProcessEvent) {
        let _ = self.event_tx.send(event);
    }
}
