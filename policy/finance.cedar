permit(principal, action == Action::"upload", resource) when { context.role == "clerk" };
permit(principal, action == Action::"edit", resource) when { context.role == "clerk" };
permit(principal, action == Action::"read", resource) when { ["clerk","approver","auditor","operator"].contains(context.role) };
permit(principal, action == Action::"review", resource) when { context.role == "approver" && context.independent };
permit(principal, action == Action::"freeze", resource) when { context.role == "operator" };
permit(principal, action == Action::"retry", resource) when { context.role == "operator" };
permit(principal == Service::"poster", action == Action::"post", resource)
when { !context.frozen && context.ready && context.verified && (context.auto || context.approved) };
