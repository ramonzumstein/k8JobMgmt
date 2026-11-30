# Prerequisites

Tested host: AlmaLinux 10.1 on WSL2 with systemd. Any Linux host with Docker Engine works. Other distributions need their own Docker install command. The rest is the same.

Resources: at least 8 GB of memory for WSL or Docker, 4 CPUs and 15 GB of free disk. In WSL, set memory in `%UserProfile%\.wslconfig`, for example:

```ini
[wsl2]
memory=12GB
processors=4
```

Run `wsl --shutdown` from Windows after a change.

The steps below need `sudo` once. After that, no step of the repository needs root.

## Docker Engine (AlmaLinux and other RHEL-family distributions)

```bash
sudo dnf -y install dnf-plugins-core
sudo dnf config-manager --add-repo https://download.docker.com/linux/rhel/docker-ce.repo
sudo dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Notes:
- WSL needs systemd. Check with `ps -p 1 -o comm=`. It must print `systemd`. If not, add `[boot]` and `systemd=true` to `/etc/wsl.conf` and restart WSL.
- The `docker` group applies only to new logins. Restart WSL (`wsl --shutdown` from Windows) or log out and in.
- If `dnf` answers 404 for the RHEL repository, use `https://download.docker.com/linux/centos/docker-ce.repo`.
- Check: `docker run --rm hello-world` prints `Hello from Docker!`. On a restricted network, Docker Hub is blocked. Use the registry mirror instead: `docker login mirror.example.com`, then `docker run --rm mirror.example.com/library/hello-world`. See [Registry mirror](configuration.md#registry-mirror-restricted-network).

## inotify limits

Kind runs every node as a container. Several nodes plus Prometheus use many inotify watches and instances. The default limits cause `too many open files` and pods that restart for no clear reason.

```bash
printf 'fs.inotify.max_user_watches=524288\nfs.inotify.max_user_instances=512\n' | sudo tee /etc/sysctl.d/99-kind.conf
sudo sysctl --system
```

Check: `sysctl fs.inotify.max_user_watches fs.inotify.max_user_instances` prints `524288` and `512`.

## kind and helm

Both are single binaries. They go to `~/.local/bin` without `sudo`. The versions match `environment/versions.env`.

```bash
mkdir -p ~/.local/bin
curl -fsSLo ~/.local/bin/kind https://kind.sigs.k8s.io/dl/v0.33.0/kind-linux-amd64
chmod +x ~/.local/bin/kind
curl -fsSL https://get.helm.sh/helm-v4.3.2-linux-amd64.tar.gz | tar -xz -C /tmp
mv /tmp/linux-amd64/helm ~/.local/bin/helm
```

Check: `kind version` prints `v0.33.0`, `helm version --short` prints `v4.3.2`. If the commands are not found, add `~/.local/bin` to `PATH` in `~/.bashrc`.

The other tools come from the distribution: `sudo dnf -y install curl openssl python3 make`. `kubectl` can be any recent client. The tested client is v1.37 against v1.35 nodes (see [Known limitations](../README.md#known-limitations)).
