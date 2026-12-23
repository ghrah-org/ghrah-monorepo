# ghrah-kernel

**English** · [简体中文](README.zh-CN.md)

**ghrah Kernel is the underlying application microkernel shared by all ghrah distributions.** The ghrah framework lets developers combine different components to build distributions for different purposes.

Kernel tracks which components are providing services and where other components can call those services. These entry points are called **service endpoints**. When one service calls another, Kernel checks whether the caller has permission to perform the requested action and transfers the data the two services need.

## Why does ghrah need a kernel on top of the operating system?

ghrah is designed for multiple agents to work together. Suppose two agents share a document. We want the author to be able to read and edit it and the reviewer to have read-only access. Even if the agents run under the same operating system account, ghrah needs to distinguish their permissions.

The operating system controls how processes access resources such as files and memory. In ghrah, multiple agents can also share the same services. **Which services may call each other and which tools an agent may use are separate questions.**

Consider a project agent writing a file in the main ghrah distribution. Core first checks the agent's permission to use the file-writing tool through the Ability system. If the check passes, Core calls Subject's workspace service on the agent's behalf. Kernel maintains the service registry and access handles. It checks **whether Core may call that service**. Subject checks which directories the agent may currently write to and whether this particular write has been approved.

## Kernel in a distribution

A distribution selects components and declares which services may run. The toolchain turns that manifest into a runtime plan. Init uses the plan to start Kernel, establish a control session, and bring up Service Manager.

```mermaid
flowchart TD
    D[Distribution manifest] -->|Toolchain builds| R[Runtime plan]
    R -->|Configures| I[Init]
    I -->|Creates| M[Service Manager]
    I -->|Starts and shuts down| K[Kernel]
    M -->|Requests process and registration changes| K
    S[Managed services] -->|Open resources and invoke actions| K
    K -->|Dispatches calls and coordinates delivery| S
    K -->|Processes, communication and memory| OS[Host operating system]
```

In v0.3.0, Init and Service Manager share a process. Kernel runs in a separate process. Service Manager decides when to start, stop, or restart a service based on dependencies and policy. Kernel uses the host operating system to create and reap processes. It ties access rights to the lifetime of each instance.

The [empty-system distribution](../examples/kernel-only/distribution.toml) includes both `ghrah-kernel` and `ghrah-service-manager` but declares no managed services. Init still starts Kernel, checks its identity, and confirms that the initial list of managed instances is empty. At shutdown, Init checks the Kernel report and exit code.

## How Kernel works

### Runtime facts and evidence

When a service starts, Kernel assigns its running instance an identity. A **Scheme** is a registration that associates a service contract and a set of actions with that instance. The naming service binds a path to a Scheme. Opening a resource returns a **handle**, a reference held by the caller's session that identifies the object and limits which actions the caller can request.

Kernel records sessions, registrations, handles, calls, and resource transfers. Authorized clients can inspect these facts through snapshots, events, and operation receipts. Each fact has a specific scope. For example, Kernel can confirm that it dispatched a write request. If the service exits before reporting the outcome, whether it committed the write can remain unknown.

### Control plane

The naming service resolves a path in the caller's namespace. The target service checks its access policy. Kernel checks the handle, the requested action, and the target instance before dispatch. Finding a name alone grants no access.

The [Kernel ABI](src/ghrah_kernel/abi.py) defines the operations that clients use across services. For example, a document service can offer a new action through its Scheme. Clients use the existing `invoke` operation to request it. The document service interprets the action, so Kernel needs no document-specific operation.

Invoking an action creates a separate reference to the call. A caller can wait for the result or request cancellation. If a wait times out, the call may still be running. Keeping the call reference lets the caller wait again without issuing a second write.

### Data plane

Small values can travel with a control message. A bounded stream lets a producer and consumer exchange bytes incrementally. When both sides negotiate read-only shared mapping, a consumer can read a snapshot in one piece or in successive windows.

Kernel checks permissions, limits resources in flight, and tracks delivery and release. The host operating system supplies the underlying buffers and mappings. The service defines what the bytes mean and which version of the document they represent.

## What happens when a service is replaced?

Suppose a reader opens a document on instance A. The naming service then binds the same path to instance B. Changing the binding, stopping A, and revoking access have distinct effects.

| What changes? | What the reader observes |
| --- | --- |
| The path now points to B | Opening the path again reaches B. The existing handle still refers to A while A is alive and the grant remains valid. |
| A exits | Invoking an action on the old handle returns `STALE_REFERENCE`. The reader must open the path again to reach B. |
| Access to a shared mapping is revoked | A read-only snapshot already delivered stays readable until released. Kernel checks permission again before handing out the next window. |

The path determines what a future open will find. The handle identifies what the reader already opened. A delivered snapshot has its own lifetime.

## 数据通道

默认通道由内核中转。Linux Python SDK 也可以通过 `KernelClient.download` 请求独立下载。
内核确认动作授权后，调用方与提供方分别用原会话领取端点，通过 Unix socket 传输正文。
`DataEndpoint` 关闭时同时释放描述符和通道引用。撤权会终止通道，已缓冲的字节仍可能被读取。
只有明确返回 `NOT_SUPPORTED` 时，附件调用方才回到原来的分块读取路径。

## Further reading

The following companion pages are reserved for future documentation.

- [Empty-system test distribution](../examples/kernel-only/README.md) — composition, startup, and shutdown checks.
- [Kernel development guidelines](docs/development.md) — responsibility boundaries and verification requirements.
- [Kernel ABI design](docs/abi.md) — the interface contract shared by Kernel and its clients.
- [Kernel mechanisms](docs/mechanisms.md) — how Kernel implements registration, calls, data transfer, and cleanup.
