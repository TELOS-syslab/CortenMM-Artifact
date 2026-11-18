# Persistent parent for direct container controllers

When a controller starts through `podman exec`, its parent can be outside the
container's PID namespace. It then sees PPID 0, which fails the ownership check
in `owned_process.py`.

Use the separate `in_container_parent.py` entry point. It stays alive, spawns the
literal command as its direct child in a new session, and waits for that exact
child. Only its own operational entry receipt permits PPID 0. A captured child
has a positive parent, exact PID/start/executable/session and a SIGKILL
parent-death guard. SIGINT/SIGTERM forward only through that child's checked
pidfd; its native controller still owns native children directly and retains
its original argv and authority contract. The launcher does not change the
container, interpreter, environment, source paths, guest inputs or timers.

Invoke the controller through the helper inside the container. Substitute the
container ID, a new receipt path, and the controller's normal command and arguments.

```sh
podman exec "$CID" setsid --wait python3 scripts/evaluation/in_container_parent.py \
  --receipt "$RUN_DIR/controller-launch.json" -- python3 "$CONTROLLER" "$@"
```

For a new Avalon Podman/crun runtime, retain genuine engine metadata with
`--read-only --read-only-tmpfs=false` and no `/run` mount. Supply explicit
`/tmp` and `/var/tmp` writable mounts; QEMU snapshot disks need the latter.
Use `--group-add keep-groups` so the host supplementary KVM group reaches the
rootless container. Inside that exact runtime, check an actual read/write KVM
open/API12 and named create/write/read/unlink in both temporary directories
before launching a gate. Keep the declared image, readonly root, cgroup namespace
and full cgroup mount required by the native study. These checks and the parent
are launch preparation; all original fresh study gates remain required.

Do not substitute `exec python3 ...`, `sh -c 'python3 ...'`, or an unrecorded
background process: these can erase the persistent parent or its wait/exit
contract. Use this helper as a CLI, not as an imported library. It accepts an
executable argv, never a shell command string. The first argv program must be the
actual executable (for Python scripts, specify the recorded Python interpreter).
The receipt's parent directory must already exist and its filename must be new.
