# **Agentic Security**

## **Treat every LLM tool call as an untrusted RPC request**

Practical engineering pattern

Advanced

One of the most important architectural decisions in production-grade agentic systems is separating **what an agent can request from what it is actually authorized to execute**.

An LLM deciding to invoke a tool does not mean it should have permission to invoke it.

This distinction becomes critical when building coding agents, software factories, multi-agent systems, and autonomous DevOps agents.

### **The problem**

Imagine a coding agent with these tools:

- Read repository files.
    
- Modify source code.
    
- Execute shell commands.
    
- Create Git commits.
    
- Deploy applications.
    

A naive implementation exposes all tools to the agent and relies on system prompts such as:

> Never execute destructive commands. Never deploy without approval.

This is not a security boundary. Prompt injection, malicious repository instructions, or compromised tool outputs can influence the model.

### **The technique: Capability-based tool authorization**

Introduce a trusted Tool Broker between the LLM and actual tool execution.

**LLM Agent**

Proposes a tool call

**Tool Broker**

Resolves trusted tool metadata and checks authorization

**Authorized**

Validate scope → Execute

**Unauthorized**

Reject → Audit

### **Java implementation**

Use immutable capabilities attached to an agent execution context.

```
enum Capability {
    REPOSITORY_READ,
    REPOSITORY_WRITE,
    SHELL_EXECUTE,
    GIT_COMMIT,
    DEPLOY
}

record AgentContext(
    String tenantId,
    String runId,
    Set<Capability> capabilities
) {}

interface AgentTool {
    String name();
    Capability requiredCapability();

    void validateScope(
        AgentContext context,
        Map<String, Object> arguments
    );

    Object execute(
        AgentContext context,
        Map<String, Object> arguments
    );
}

final class ToolBroker {

    private final Map<String, AgentTool> registry;

    ToolBroker(List<AgentTool> tools) {
        this.registry = tools.stream()
            .collect(Collectors.toUnmodifiableMap(
                AgentTool::name, Function.identity()
            ));
    }

    public Object invoke(
        AgentContext context,
        String toolName,
        Map<String, Object> arguments
    ) {
        // Resolve permissions from trusted tool metadata.
        AgentTool tool = Objects.requireNonNull(
            registry.get(toolName),
            "Unknown tool"
        );

        // 1. Check execution capabilities.
        if (!context.capabilities()
                .contains(tool.requiredCapability())) {
            throw new SecurityException(
                "Capability not granted: " + toolName
            );
        }

        // 2. Validate tenant, repository, path and other scopes.
        tool.validateScope(context, arguments);

        // 3. Execute only after authorization.
        return tool.execute(context, arguments);
    }
}
```

The important detail: the model cannot specify its own required capability. That comes from the trusted tool registry.

### **Take it further in production**

| Control             | Purpose                                                     |
| ------------------- | ----------------------------------------------------------- |
| Least privilege     | Give each agent only necessary capabilities                 |
| Argument validation | Prevent path traversal, tenant escape and unsafe parameters |
| Execution sandbox   | Isolate shell and code execution                            |
| Human approval      | Require authorization for sensitive operations              |
| Audit trail         | Record agent, tool, arguments, decision and outcome         |
| Resource quotas     | Limit execution time, tokens, API calls and costs           |

### **Key takeaway**

**Never make the LLM your security enforcement mechanism.**

The LLM should decide what it wants to do. Your harness should independently decide whether it is allowed to do it.

This architecture also gives you a powerful foundation for multi-agent systems: different agents can share the same tool infrastructure while having completely different permissions.

**Engineering challenge**

When designing a software factory, consider these three agent roles:

- Planner: repository read only.
    
- Coder: repository read and write.
    
- Release agent: deployment access, but only after an approval gate.
    

All three use the same Tool Broker, but receive different capabilities.

That is a much stronger security architecture than trying to control three different agents through three different system prompts.