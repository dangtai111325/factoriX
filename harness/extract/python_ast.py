import ast


def static_string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def extract(content, path):
    tree = ast.parse(content, filename=path)
    symbols, refs, routes = [], [], []

    def visit(body, prefix=''):
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + node.name
                symbols.append((name, 'class' if isinstance(node, ast.ClassDef) else 'function', node.lineno, node.end_lineno))
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in {'get','post','patch','put','delete','options','head','websocket'} and dec.args:
                        route = static_string(dec.args[0])
                        if route and route.startswith('/'):
                            routes.append((dec.func.attr.upper(), route, dec.lineno, name))
                visit(node.body, name + '.')
            elif not isinstance(node, ast.expr):
                visit(list(ast.iter_child_nodes(node)), prefix)
    visit(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            refs.extend(('import', a.name, node.lineno) for a in node.names)
        if isinstance(node, ast.ImportFrom):
            stem = '.' * node.level + (node.module or '')
            if stem:
                refs.append(('import', stem, node.lineno))
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else '<dynamic>'
            refs.append(('direct_call' if isinstance(fn, ast.Name) else 'call', name, node.lineno))
    return symbols, refs, routes
