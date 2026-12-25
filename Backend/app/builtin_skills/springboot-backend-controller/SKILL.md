---
name: springboot-backend-controller
description: >-
  Implement Controller-stage HTTP adaptation, BeeResponseEntity response wrapping,
  and endpoint authorization annotations.
---

# springboot-backend-controller

## Prerequisite Checks Are Complete

**Dependencies and shared runtime configuration have already been checked by
preceding tasks. Do not repeat these checks.**

Do not read or search `pom.xml`, `application*.yml`, `application*.properties`, or
infrastructure configuration classes to recheck dependencies or runtime setup.
Reuse the completed setup and focus on the current task's implementation.

## Implement HTTP Adaptation

Read `implementation_contract.api_contract` for the current endpoint's HTTP method,
path, parameters, request structure, and response structure.

Reuse the module Controller, completed Application Service, and internal DTOs.
Keep business processing in the Service.

Read the Controller, delegated Service method signature, and relevant DTOs first.
Read other supporting types only to resolve unclear usage, locating their source
files from the workspace tree and imports. Finish when all required checks have a
definite result.

## Check Endpoint Routes

Use `backend_servlet_context_path` in Backend Workspace Context, read by the
platform from the installed template's `application.yml` at
`server.servlet.context-path` or `server.servlet.contextPath`. An empty value
means the servlet adds no prefix.

For `GET /api/products/{id}` with context path `/api`, use
`@RequestMapping("/products")` with `@GetMapping("/{id}")`. With an empty
context path, use `@RequestMapping("/api/products")` with that same method mapping.
These rules apply to all endpoints, including Runiu and external API integrations.
For a Runiu contract with context path `/api`, use `@RequestMapping("/runiu")`
on the Controller and put the entire remaining path from the confirmed contract
in `@PostMapping`, including every trailing `/new` segment.
Match the confirmed HTTP method and full public path against the combination of
context path, class mapping, and method mapping. If a configured non-empty
context path does not match the confirmed path prefix, report a contract
mismatch. Keep shared route segments in the class mapping.

Reuse the matching handler and preserve other existing routes.

## Bind Request Parameters

Read `parameters` and the request structure referenced by `request_schema_ref`.
Bind parameters according to their declared locations:

- Request body: `@RequestBody`.
- Path parameters: `@PathVariable`.
- Query parameters: `@RequestParam`.
- Request headers: `@RequestHeader`.

Use the completed request DTOs and apply `@Valid` according to the project's
existing validation conventions.

Follow the HTTP contract for parameter names, required flags, and default values.
Do not add extra field-value validation.

## Delegate to the Service and Wrap Responses

Read the actual Application Service method signature and pass the bound parameters
to the corresponding method.

For each Endpoint listed in `implementation_contract.runiu_endpoint_ids`, import
the installed template class named by `implementation_contract.runiu_response_type`
(`com.cmbchina.backend.runiu.application.dto.RuNiuResponse`). Return this type
directly as HTTP 200 JSON. Based on the Application Service's internal boolean,
return `RuNiuResponse.success()` or `RuNiuResponse.failure()`. The template owns
the three response fields and serializes `body` as null. Use the exact installed
type and factories. Never create a nested or standalone response DTO, add response
constants required by the template, or wrap its return value. If a template class
or factory is missing or incompatible, report the template mismatch in the task
result. Preserve normal authentication and request validation.
Check the current Java source when resolving the response type. The install
receipt records the original template bundle and may predate a source update.
When revising an existing Runiu handler, replace the generated response type
with the imported template type and remove the unused nested DTO.

For other endpoint responses, use
`com.cmb.bee.web.entity.BeeResponseEntity<T>`.
Return successful results through `BeeResponseEntity.success(body)`;
when there is no business body, use `BeeResponseEntity.success()`.

`response_schema_ref` describes the business body `T` inside the wrapper.

```java
/**
 * 创建商品，委派应用服务并返回统一响应。
 */
@PostMapping
public BeeResponseEntity<ProductDetailResponse> createProduct(
        @Valid @RequestBody CreateProductRequest request) {
    return BeeResponseEntity.success(
            productApplicationService.createProduct(request));
}
```

Choose the class mapping using the context-path rules above so this example
handles `POST /api/products`.
Use the routes, DTOs, and Service corresponding to the current task.

Apply the HTTP response status when explicitly specified by the contract.
Let the existing global exception handler process validation failures and business
exceptions.

## Resource Authorization

Check the entry for the current endpoint in
`implementation_contract.authorization_constraints`.

When `operationResourceKeys` is non-empty, read the
[Controller Resource Authorization Reference](references/controller-resource-authorization.md)
and add the authorization annotation.

When no resource authorization is declared, do not add `@RequireAnyResource`.
`authentication.required` alone does not determine resource authorization.
