---
name: springboot-runiu-api
description: Generate a Java 8 application API that invokes the installed Runiu ticket service from confirmed one-to-one request mappings.
---

# Generate a Runiu API

Apply this skill to the Business task whose confirmed `api_design.runiu` contains
`relatedKey` and `fields`. Each field contains the exact Runiu `key` and the
confirmed application parameter reference `request` (location and full field path).

1. Read the installed Java definitions of `ReleaseConfirmItem`,
   `RuNiuTicketCreateReq`, and `RuNiuApplicationService`. Reuse those types
   and the existing Spring service. If a required template type is missing
   or incompatible, report the mismatch through the task result.
2. Build one `ReleaseConfirmItem` per confirmed field. Copy the target key
   verbatim and assign the request parameter's runtime value directly. Resolve
   body paths through the request DTO and use the already bound argument for
   a path, query, or header parameter. Preserve Java value types and nulls
   according to the API contract. Keep the configured order and set only
   `key` and `value`.
3. Pass the list and the literal confirmed `relatedKey` to the template
   constructor. Call `RuNiuApplicationService.createRuNiuTicket` once per
   invocation from the application Service. Read the template's success and
   failure behavior. Return the confirmed result DTO with `success=true` and
   `message="发起孺牛成功"` when the workflow starts. Convert template call
   failures to `success=false` and `message="发起孺牛失败"`. Keep request
   validation and authentication in their usual paths. Use the ticket DTO
   internally and keep ticket fields out of the response.
4. Leave route binding and serialization of the result DTO to the Controller task.
   Keep the template sources, configuration, and dependencies outside the
   generated endpoint's changes.

For the example body DTO `FooRequest`, with the four confirmed mappings and
a sample related key `release_submit`:

```java
List<ReleaseConfirmItem> fields = Arrays.asList(
        ReleaseConfirmItem.builder().key("applicationName").value(request.getName()).build(),
        ReleaseConfirmItem.builder().key("releaseVersion").value(request.getVersion()).build(),
        ReleaseConfirmItem.builder().key("releaseReason").value(request.getReason()).build(),
        ReleaseConfirmItem.builder().key("operator").value(request.getOperatorId()).build()
);
RuNiuTicketCreateReq ticketRequest = new RuNiuTicketCreateReq(fields, "release_submit");
RuNiuTicketDTO ticket = ruNiuApplicationService.createRuNiuTicket(ticketRequest);
```

Use the actual confirmed key, fields and DTO for the current endpoint. Do not
infer mappings from names or descriptions, wrap the caller's request in a
generic transport object, or generate a Feign client or a new HTTP request.
