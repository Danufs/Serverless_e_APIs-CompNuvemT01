import json
import os
import uuid
from datetime import datetime, timezone
import boto3
from boto3.dynamodb.conditions import Attr, Key

dynamodb = boto3.resource("dynamodb")
books_table = dynamodb.Table(os.environ["BOOKS_TABLE"])
profile_books_table = dynamodb.Table(os.environ["PROFILE_BOOKS_TABLE"])
DEFAULT_LOCALE = os.environ.get("DEFAULT_LOCALE", "en")

VALID_STATUSES = {"NOT_YET_READ", "READING", "READ"}

I18N = {
    "en": {
        "book_added": "Book added to library catalog.",
        "book_already_exists": "This book is already registered in the library.",
        "book_updated": "Book updated successfully.",
        "book_deleted": "Book deleted from library and all profiles.",
        "added_to_profile": "Book added to profile reading list.",
        "removed_from_profile": "Book deleted from profile list (kept in library).",
        "status_updated": "Reading status updated.",
        "invalid_status": "Invalid status. Use NOT_YET_READ, READING, or READ.",
        "missing_fields": "Please fill in all required fields.",
        "missing_profile": "Profile ID is required.",
        "missing_book_info": "Provide a Book ID or both Title and Author.",
        "book_not_found": "Could not find the requested book.",
        "profile_not_found": "Could not find a profile with that ID.",
        "delete_failed": "Could not complete the delete request. Check API Gateway deployment and CORS.",
        "invalid_json": "Invalid JSON request body.",
        "not_found": "Requested endpoint or resource was not found.",
        "statuses": {
            "NOT_YET_READ": "Not Yet Read",
            "READING": "Reading",
            "READ": "Read",
        },
    },
    "pt-br": {
        "book_added": "Livro adicionado ao catálogo da biblioteca.",
        "book_already_exists": "Este livro já está cadastrado na biblioteca.",
        "book_updated": "Livro atualizado com sucesso.",
        "book_deleted": "Livro excluído da biblioteca e de todos os perfis.",
        "added_to_profile": "Livro adicionado à lista de leitura do perfil.",
        "removed_from_profile": "Livro excluído da lista do perfil (mantido na biblioteca).",
        "status_updated": "Status de leitura atualizado.",
        "invalid_status": "Status inválido. Use NOT_YET_READ, READING ou READ.",
        "missing_fields": "Preencha todos os campos obrigatórios.",
        "missing_profile": "O ID do perfil é obrigatório.",
        "missing_book_info": "Informe o ID do livro ou Título e Autor.",
        "book_not_found": "Não foi possível encontrar o livro solicitado.",
        "profile_not_found": "Não foi possível encontrar um perfil com esse ID.",
        "delete_failed": "Não foi possível concluir a exclusão. Verifique a implantação da API e o CORS.",
        "invalid_json": "Corpo da requisição JSON inválido.",
        "not_found": "Endpoint ou recurso solicitado não foi encontrado.",
        "statuses": {
            "NOT_YET_READ": "Ainda não lido",
            "READING": "Lendo",
            "READ": "Lido",
        },
    },
}


def resolve_locale(event):
    qs = event.get("queryStringParameters") or {}
    lang = (qs.get("lang") or "").strip().lower()
    if not lang:
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        accept_lang = headers.get("accept-language", "").lower()
        lang = "pt-br" if "pt" in accept_lang else DEFAULT_LOCALE
    return "pt-br" if lang.startswith("pt") else "en"


def response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type,Authorization,Accept-Language",
            "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
        },
        "body": json.dumps(body, ensure_ascii=False),
    }


def normalize_status(raw_status):
    if not raw_status:
        return "NOT_YET_READ"
    mapping = {
        "not_yet_read": "NOT_YET_READ",
        "not yet read": "NOT_YET_READ",
        "ainda não lido": "NOT_YET_READ",
        "ainda nao lido": "NOT_YET_READ",
        "reading": "READING",
        "lendo": "READING",
        "read": "READ",
        "finished": "READ",
        "lido": "READ",
        "concluído": "READ",
        "concluido": "READ",
    }
    return mapping.get(raw_status.strip().lower(), raw_status.strip().upper())


def find_duplicate_book(title, author):
    title_lower = title.strip().lower()
    author_lower = author.strip().lower()
    if not title_lower or not author_lower:
        return None
    scan_res = books_table.scan(
        FilterExpression=Attr("TitleLower").eq(title_lower) & Attr("AuthorLower").eq(author_lower)
    )
    items = scan_res.get("Items", [])
    return items[0] if items else None


def get_or_create_book_catalog(payload):
    title = (payload.get("title") or "").strip()
    author = (payload.get("author") or "").strip()
    if not title or not author:
        return None, False

    duplicate = find_duplicate_book(title, author)
    if duplicate:
        return duplicate, True

    book_id = (payload.get("bookId") or payload.get("isbn") or "").strip()
    if not book_id:
        book_id = f"book-{uuid.uuid4().hex[:10]}"

    existing = books_table.get_item(Key={"BookId": book_id}).get("Item")
    if existing:
        return existing, True

    now = datetime.now(timezone.utc).isoformat()
    item = {
        "BookId": book_id,
        "EntityType": "BOOK",
        "Title": title,
        "Author": author,
        "TitleLower": title.lower(),
        "AuthorLower": author.lower(),
        "UpdatedAt": now,
        "CreatedAt": now,
    }
    if payload.get("isbn"):
        item["Isbn"] = str(payload["isbn"]).strip()

    books_table.put_item(Item=item)
    return item, False


def lambda_handler(event, context):
    locale = resolve_locale(event)
    msg = I18N[locale]

    method = event.get("httpMethod", "")
    path = event.get("path", "")
    path_params = event.get("pathParameters") or {}
    qs = event.get("queryStringParameters") or {}

    try:
        body = json.loads(event["body"]) if event.get("body") else {}
    except json.JSONDecodeError:
        return response(400, {"error": msg["invalid_json"], "locale": locale})

    # POST /books -> Add book ONLY to library catalog (reject duplicates)
    if path.endswith("/books") and "/profiles/" not in path and method == "POST":
        book, already_exists = get_or_create_book_catalog(body)
        if not book:
            return response(400, {"error": msg["missing_fields"], "locale": locale})
        if already_exists:
            return response(
                409,
                {"error": msg["book_already_exists"], "book": book, "locale": locale},
            )
        return response(201, {"message": msg["book_added"], "book": book, "locale": locale})

    # GET /books -> List books in catalog
    if path.endswith("/books") and "/profiles/" not in path and method == "GET":
        scan_resp = books_table.scan(Limit=100)
        return response(200, {"books": scan_resp.get("Items", []), "locale": locale})

    # PUT /books/{bookId} -> Edit book title/author in catalog & sync to profiles
    if "/books/" in path and "/profiles/" not in path and method == "PUT":
        book_id = (path_params.get("bookId") or "").strip()
        title = (body.get("title") or "").strip()
        author = (body.get("author") or "").strip()
        if not book_id or not title or not author:
            return response(400, {"error": msg["missing_fields"], "locale": locale})

        existing = books_table.get_item(Key={"BookId": book_id}).get("Item")
        if not existing:
            return response(404, {"error": msg["book_not_found"], "locale": locale})

        duplicate = find_duplicate_book(title, author)
        if duplicate and duplicate.get("BookId") != book_id:
            return response(
                409,
                {"error": msg["book_already_exists"], "book": duplicate, "locale": locale},
            )

        now = datetime.now(timezone.utc).isoformat()
        updated_book = books_table.update_item(
            Key={"BookId": book_id},
            UpdateExpression="SET Title = :t, Author = :a, TitleLower = :tl, AuthorLower = :al, UpdatedAt = :ua",
            ExpressionAttributeValues={
                ":t": title,
                ":a": author,
                ":tl": title.lower(),
                ":al": author.lower(),
                ":ua": now,
            },
            ReturnValues="ALL_NEW",
        ).get("Attributes", {})

        linked_rows = profile_books_table.scan(
            FilterExpression=Attr("BookId").eq(book_id)
        ).get("Items", [])
        for row in linked_rows:
            profile_books_table.update_item(
                Key={"UserId": row["UserId"], "BookId": book_id},
                UpdateExpression="SET Title = :t, Author = :a, UpdatedAt = :ua",
                ExpressionAttributeValues={":t": title, ":a": author, ":ua": now},
            )

        return response(
            200,
            {"message": msg["book_updated"], "book": updated_book, "locale": locale},
        )

    # DELETE /books/{bookId} -> Delete book from library catalog AND all profile lists
    if "/books/" in path and "/profiles/" not in path and method == "DELETE":
        book_id = (path_params.get("bookId") or "").strip()
        if not book_id:
            return response(400, {"error": msg["missing_fields"], "locale": locale})

        existing = books_table.get_item(Key={"BookId": book_id}).get("Item")
        if not existing:
            return response(404, {"error": msg["book_not_found"], "locale": locale})

        try:
            books_table.delete_item(Key={"BookId": book_id})
            linked_rows = profile_books_table.scan(
                FilterExpression=Attr("BookId").eq(book_id)
            ).get("Items", [])
            for row in linked_rows:
                profile_books_table.delete_item(
                    Key={"UserId": row["UserId"], "BookId": book_id}
                )
        except Exception as exc:
            return response(500, {"error": f"{msg['delete_failed']} ({exc})", "locale": locale})

        return response(
            200,
            {"message": msg["book_deleted"], "bookId": book_id, "locale": locale},
        )

    # POST /profiles/{userId}/books -> Add book to profile (reuse existing catalog book if found)
    if "/profiles/" in path and path.endswith("/books") and method == "POST":
        user_id = (path_params.get("userId") or body.get("userId") or "").strip()
        status = normalize_status(body.get("status"))
        if not user_id:
            return response(400, {"error": msg["missing_profile"], "locale": locale})
        if status not in VALID_STATUSES:
            return response(400, {"error": msg["invalid_status"], "locale": locale})

        book_id = (body.get("bookId") or "").strip()
        book_item = None
        if book_id:
            book_item = books_table.get_item(Key={"BookId": book_id}).get("Item")
            if not book_item and not ((body.get("title") or "").strip() and (body.get("author") or "").strip()):
                return response(404, {"error": msg["book_not_found"], "locale": locale})

        if not book_item:
            book_item, _ = get_or_create_book_catalog(body)
            if not book_item:
                return response(400, {"error": msg["missing_book_info"], "locale": locale})
            book_id = book_item["BookId"]

        now = datetime.now(timezone.utc).isoformat()
        profile_entry = {
            "UserId": user_id,
            "BookId": book_id,
            "Title": book_item["Title"],
            "Author": book_item["Author"],
            "Status": status,
            "StatusLabel": msg["statuses"][status],
            "UpdatedAt": now,
        }
        profile_books_table.put_item(Item=profile_entry)
        return response(
            201,
            {
                "message": msg["added_to_profile"],
                "profileBook": profile_entry,
                "book": book_item,
                "locale": locale,
            },
        )

    # GET /profiles/{userId}/books -> Get profile reading list
    if "/profiles/" in path and path.endswith("/books") and method == "GET":
        user_id = (path_params.get("userId") or "").strip()
        if not user_id:
            return response(400, {"error": msg["missing_profile"], "locale": locale})

        raw_status = qs.get("status")
        if raw_status:
            status = normalize_status(raw_status)
            if status not in VALID_STATUSES:
                return response(400, {"error": msg["invalid_status"], "locale": locale})
            res = profile_books_table.query(
                IndexName="UserStatusIndex",
                KeyConditionExpression=Key("UserId").eq(user_id) & Key("Status").eq(status),
            )
        else:
            res = profile_books_table.query(
                KeyConditionExpression=Key("UserId").eq(user_id)
            )

        items = res.get("Items", [])

        for item in items:
            st = item.get("Status", "NOT_YET_READ")
            item["StatusLabel"] = msg["statuses"].get(st, st)

        return response(
            200,
            {
                "userId": user_id,
                "count": len(items),
                "books": items,
                "locale": locale,
            },
        )

    # PUT /profiles/{userId}/books/{bookId} -> Update reading status
    if "/profiles/" in path and "/books/" in path and method == "PUT":
        user_id = (path_params.get("userId") or "").strip()
        book_id = (path_params.get("bookId") or "").strip()

        if not user_id or not book_id:
            return response(400, {"error": msg["missing_fields"], "locale": locale})

        existing_profile = profile_books_table.get_item(Key={"UserId": user_id, "BookId": book_id}).get("Item")
        if not existing_profile:
            return response(404, {"error": msg["book_not_found"], "locale": locale})

        status = normalize_status(body.get("status") or existing_profile.get("Status"))
        if status not in VALID_STATUSES:
            return response(400, {"error": msg["invalid_status"], "locale": locale})

        now = datetime.now(timezone.utc).isoformat()
        updated = profile_books_table.update_item(
            Key={"UserId": user_id, "BookId": book_id},
            UpdateExpression="SET #st = :st, #sl = :sl, UpdatedAt = :ua",
            ExpressionAttributeNames={"#st": "Status", "#sl": "StatusLabel"},
            ExpressionAttributeValues={
                ":st": status,
                ":sl": msg["statuses"][status],
                ":ua": now,
            },
            ReturnValues="ALL_NEW",
        )
        return response(
            200,
            {
                "message": msg["status_updated"],
                "profileBook": updated.get("Attributes", {}),
                "locale": locale,
            },
        )

    # DELETE /profiles/{userId}/books/{bookId} -> Delete book ONLY from this profile (keep in library)
    if "/profiles/" in path and "/books/" in path and method == "DELETE":
        user_id = (path_params.get("userId") or "").strip()
        book_id = (path_params.get("bookId") or "").strip()
        if not user_id or not book_id:
            return response(400, {"error": msg["missing_fields"], "locale": locale})

        existing_profile = profile_books_table.get_item(Key={"UserId": user_id, "BookId": book_id}).get("Item")
        if not existing_profile:
            return response(404, {"error": msg["book_not_found"], "locale": locale})

        try:
            profile_books_table.delete_item(Key={"UserId": user_id, "BookId": book_id})
        except Exception as exc:
            return response(500, {"error": f"{msg['delete_failed']} ({exc})", "locale": locale})

        return response(
            200,
            {"message": msg["removed_from_profile"], "bookId": book_id, "locale": locale},
        )

    # GET /search?type=books|profiles&q=... -> Search books or profiles
    if path.endswith("/search") and method == "GET":
        search_type = (qs.get("type") or "books").strip().lower()
        q = (qs.get("q") or "").strip().lower()

        if search_type == "profiles":
            scan_res = profile_books_table.scan(Limit=200)
            profiles_map = {}
            for row in scan_res.get("Items", []):
                uid = row["UserId"]
                if q and q not in uid.lower():
                    continue
                if uid not in profiles_map:
                    profiles_map[uid] = {
                        "userId": uid,
                        "totalBooks": 0,
                        "notYetRead": 0,
                        "reading": 0,
                        "read": 0,
                    }
                profiles_map[uid]["totalBooks"] += 1
                st = row.get("Status")
                if st == "NOT_YET_READ":
                    profiles_map[uid]["notYetRead"] += 1
                elif st == "READING":
                    profiles_map[uid]["reading"] += 1
                elif st == "READ":
                    profiles_map[uid]["read"] += 1

            results = list(profiles_map.values())
            if not results:
                return response(404, {"error": msg["profile_not_found"], "type": "profiles", "locale": locale})

            return response(
                200,
                {"type": "profiles", "results": results, "locale": locale},
            )

        filter_expr = None
        if q:
            filter_expr = Attr("TitleLower").contains(q) | Attr("AuthorLower").contains(q) | Attr("BookId").contains(q)

        scan_kwargs = {"Limit": 100}
        if filter_expr is not None:
            scan_kwargs["FilterExpression"] = filter_expr

        book_res = books_table.scan(**scan_kwargs)
        results = book_res.get("Items", [])
        if not results:
            return response(404, {"error": msg["book_not_found"], "type": "books", "locale": locale})

        return response(
            200,
            {"type": "books", "results": results, "locale": locale},
        )

    return response(404, {"error": msg["not_found"], "locale": locale})
