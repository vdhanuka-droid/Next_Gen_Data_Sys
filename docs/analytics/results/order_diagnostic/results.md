# SQL result row order and analytical-answer correctness

## Question

Can the order of SQL result rows change the validity of an agent's final answer when every returned value is unchanged?

## Task and controlled input

The task is the existing taxi borough/payment analysis (T02). The base history is measured trial b1_C, whose SQL values were correct but whose final JSON was malformed. Three conditions replay the same history immediately before its final model response:

- **original:** the exact original borough-result order.
- **sorted:** borough rows sorted alphabetically by borough name.
- **successful_order:** rows in the order from the earlier successful b1_B trial, used as a development positive control.

The system/user prompts, SQL, tool-call IDs, result columns, numerical values, payment results and native tool definitions are identical. Only the borough rows' order changes. Multiset checks reject any information change. No database query or tool-selection step is rerun.

Qwen3-8B uses the previous weights and settings: thinking off, temperature 0, seed 300, context 24576 and output budget 2048. Three warm-ups are excluded; three randomized blocks contain all three conditions. Each condition has one attempt per block, with no retries or answer repair. This is a fixed-history development diagnostic, not an end-to-end performance benchmark.

## Results

| Result-row order | Complete correct final answers |
|---|---:|
| Original failed-history order | 0/3 |
| Alphabetically sorted | 3/3 |
| Historical successful order | 3/3 |

The original order reproduced the malformed JSON at the same location, omitting the average-fare field for Staten Island. Both alternate orders produced all required answer fields with correct values. Their factual statements about credit-card share (84.98%) and higher mean fare ($18.34 versus $18.23 for cash) were supported by the unchanged SQL evidence. Reviews are attributed to the assistant, not to a human.

This isolates a row-order effect for this history and model configuration. It does not establish reliability across other histories or models. The successful-order control was chosen with knowledge of its earlier outcome; it is not an unbiased estimate of an optimal ordering. The alphabetic ordering rule was fixed before diagnostic execution and does not use reference answers.

## Implication for the executor

SQL GROUP BY results without an explicit ORDER BY need not have stable row order. Equivalent tool values can therefore produce different model inputs. A deterministic serialization policy is a concrete candidate remedy: order complete unordered results consistently, preserve explicit SQL ordering, and retain original engine rows in the trace. Its effectiveness must be evaluated separately in complete agent runs.

## Evidence

The files beside this report contain exact model-input histories, the fixed schedule, all raw responses, correctness checks, evidence/interpretation reviews, environment and source hashes. The corresponding plan is config/diagnostic_plans/taxi_result_order_v1.json. Latencies in summary.json measure only final-answer generation and must not be reported as end-to-end speedup.
