# **Agent Harness Engineering**

## **Build deterministic replay for production agent runs**

Production engineering

Advanced

One of the biggest challenges in production agentic systems is debugging failures that you cannot reliably reproduce.

Imagine a coding agent that occasionally:

- Chooses the wrong tool.
    
- Enters an infinite reasoning/tool-call loop.
    
- Modifies an unrelated file.
    
- Produces different results for the same task.
    
- Fails after 12 successful tool calls.
    

You inspect the logs, but you cannot reproduce the exact execution because the LLM is nondeterministic and external tools have changed their state.

**The technique: Event-sourced execution traces + deterministic replay.**

### **1. Record every decision boundary**

Don't just log the final answer or model prompt. Capture the complete execution lifecycle.

## **Agent execution trace**

1. **User input**
    
    Task, input context and run configuration.
    
2. **LLM request**
    
    Model, prompt version, parameters and context references.
    
3. **LLM response**
    
    Raw response, tool selection and structured arguments.
    
4. **Tool execution**
    
    Tool name, arguments, authorization decision, duration and result.
    
5. **State transition**
    
    Updated agent state, iteration number and token consumption.
    
6. **Final output**
    
    Result, termination reason and evaluation metrics.
    

Each event should have a monotonically increasing sequence number, run ID, correlation ID and timestamp.

### **2. Implement replayable boundaries in Java**

The important architectural decision is to abstract model and tool execution behind interfaces.

```
interface ModelGateway {
    ModelResponse complete(ModelRequest request);
}

interface ToolGateway {
    ToolResult execute(ToolCall call);
}

record ReplayContext(
    String runId,
    boolean replayMode
) {}
```

Your production implementation calls real services. Your replay implementation returns recorded responses in their original sequence.

For example:

```
@Test
void shouldReplayFailedAgentExecution() {

    var trace = TraceLoader.load(
        "traces/failed-run-1024.jsonl"
    );

    var model = new ReplayModelGateway(trace);
    var tools = new ReplayToolGateway(trace);

    var harness = new AgentHarness(model, tools);

    var result = harness.run(trace.originalInput());

    assertThat(result.finalState())
        .isEqualTo(trace.expectedFinalState());

    assertThat(result.toolCalls())
        .containsExactlyElementsOf(
            trace.expectedToolCalls()
        );
}
```

The replay gateways must never execute real external side effects. They consume recorded responses and fail explicitly if the execution diverges from the recorded sequence.

### **3. Make the trace production-grade**

|Trace field|Why it matters|
|---|---|
|`run_id`|Reconstruct one complete execution|
|`sequence_id`|Preserve event ordering|
|`prompt_version`|Identify prompt regressions|
|`model_version`|Track model behavior changes|
|`tool_schema_version`|Detect incompatible tool contracts|
|`arguments_hash`|Compare tool inputs|
|`latency_ms`|Identify bottlenecks|
|`token_usage`|Analyze cost|
|`idempotency_key`|Prevent duplicate side effects on retries|

Also redact secrets and sensitive user data before persistence. Store references or protected payloads where possible.

### **4. Three powerful applications**

**Production debugging**

Reproduce a failed agent execution locally without calling the original LLM or external APIs.

**Model regression testing**

Replay the same input against a new model or prompt version and compare tool selection, final results, latency and cost.

**Agent observability**

Build metrics around tool failure rates, loop frequency, token consumption and agent termination reasons.

### **5. An important distinction**

There are two different replay strategies:

- **Deterministic replay:** Use recorded LLM responses and tool results to reproduce the original execution.
    
- **Counterfactual replay:** Keep the original input but call a different model or prompt to evaluate alternative behavior.
    

Don't confuse the two. Counterfactual replay is an experiment, not reproduction.

### **Key takeaway**

**An agent execution should be treated as a replayable software transaction, not an opaque sequence of LLM calls.**

If you're building a software factory or multi-agent platform, this becomes especially valuable: you can reproduce failures, compare agent versions, run regression suites and measure improvements without relying exclusively on live production experiments.

**My architectural recommendation:** Make trace recording and replay native capabilities of your agent harness from day one, rather than adding them after production failures start appearing.

This is one of the foundations of a genuinely testable, observable and reliable agentic software factory.