import re
import random
from datetime import datetime

from ..processes.crwl import extract_data
from ..processes.crwl_api import crwl_api
from ..processes.itemku_api import itemku_api
from ..utils.update_messages import (
    update_with_min_price_message,
    update_with_comparing_seller_message,
)
from ..models.crwl_api_models import Product as CrwlProduct
from ..utils.logger import logger
from ..shared.consts import KEYWORD_SPLIT_BY_CHARACTER
from app.service.data_cache import CachedRow, get_cache
from app.utils.date_time import formated_datetime


def update_cache_note(cached_row: CachedRow, note: str, last_update: str = None):
    """Update note and last_update in cache"""
    now = datetime.now()
    cache = get_cache()
    
    # If last_update not provided, format current time
    if last_update is None:
        last_update = formated_datetime(now)
    
    cache.update_fields(
        index=cached_row.index,
        note=note,
        last_update=last_update
    )


def __filter_lower_than_target_price(
    products: list[CrwlProduct],
    target_price: int,
) -> list[CrwlProduct]:
    return [product for product in products if product.price < target_price]


def update_product_price(
    product_id: int,
    target_price: int,
):
    itemku_api.update_price(
        product_id=product_id,
        new_price=target_price,
    )

    return


def extract_product_id_from_product_link(
    product_link: str,
) -> int:
    pattern = r"/dagangan/(\d+)/edit"

    match = re.search(pattern, product_link)
    if match:
        extracted_id = match.group(1)
        return int(extracted_id)

    raise Exception("Can extract product id ")


def update_by_min_price_or_max_price(
    cached_row: CachedRow,
    min_price: int,
    max_price: int | None,
) -> int:
    if max_price:
        target_price = max_price

    else:
        target_price = min_price

    # Make sure price % 100 == 0
    target_price = itemku_api.valid_price(target_price)

    product_id = extract_product_id_from_product_link(cached_row.Product_link)

    update_product_price(
        product_id=product_id,
        target_price=target_price,
    )

    return target_price


def calculate_competitive_price(
    cached_row: CachedRow,
    min_price: int,
    compare_price: int,
) -> int:
    if compare_price - cached_row.DONGIAGIAM_MAX >= min_price:
        min_target = compare_price - cached_row.DONGIAGIAM_MAX
    else:
        min_target = min_price
    if compare_price - cached_row.DONGIAGIAM_MIN >= min_price:
        max_target = compare_price - cached_row.DONGIAGIAM_MIN
    else:
        max_target = min_price

    target_price = random.randint(min_target, max_target)

    valid_target_price = itemku_api.valid_price(target_price)

    return valid_target_price


def check_product_compare_flow(
    sb,
    cached_row: CachedRow,
    check_mode: str,
):
    logger.info(f"Processing for {cached_row.Product_name}")
    logger.info(f"Crawling at: {cached_row.PRODUCT_COMPARE}")
    
    min_price = cached_row.min_price_value
    max_price = cached_row.max_price_value
    blacklist = cached_row.blacklist_value

    crwl_api_res = extract_data(
        sb,
        api=crwl_api,
        url=cached_row.PRODUCT_COMPARE,
    )

    products = crwl_api_res.data.data

    valid_products = []

    valid_keywords_products: list[CrwlProduct] = []

    min_price_product: CrwlProduct | None = None

    for _product in products:
        # Check shopname not in backlist
        if _product.seller.shop_name not in blacklist:
            # Check Include and Exclude keyword in product name
            if (
                (
                    cached_row.INCLUDE_KEYWORD
                    and all(
                        (
                            keyword.lower()
                            in _product.name.lower() + _product.server_name.lower()
                            if _product.server_name
                            else ""
                        )
                        for keyword in cached_row.INCLUDE_KEYWORD.split(
                            KEYWORD_SPLIT_BY_CHARACTER
                        )
                    )
                )
                or cached_row.INCLUDE_KEYWORD is None
            ) and (
                cached_row.EXCLUDE_KEYWORD
                and not any(
                    (
                        keyword.lower()
                        in _product.name.lower() + _product.server_name.lower()
                        if _product.server_name
                        else ""
                    )
                    for keyword in cached_row.EXCLUDE_KEYWORD.split(
                        KEYWORD_SPLIT_BY_CHARACTER
                    )
                )
                or cached_row.EXCLUDE_KEYWORD is None
            ):
                # print(f"VALID: {_product}")
                valid_keywords_products.append(_product)
                # Check product price in valid range
                if (max_price and min_price <= _product.price <= max_price) or (
                    max_price is None and min_price <= _product.price
                ):
                    valid_products.append(_product)
                    if (
                        min_price_product is None
                        or _product.price < min_price_product.price
                    ):
                        min_price_product = _product

    logger.info(f"Number of product: {len(products)}")
    logger.info(f"Valid products: {len(valid_products)}")

    # Determine target price
    target_price = None
    note_message = ""
    last_update_message = ""
    
    if min_price_product is None:
        logger.info("No valid competitor found, updating by min/max price")
        
        target_price = update_by_min_price_or_max_price(
            cached_row=cached_row,
            min_price=min_price,
            max_price=max_price,
        )

        note_message, last_update_message = update_with_min_price_message(
            price=target_price,
            price_min=min_price,
            price_max=max_price,
            lower_min_price_products=__filter_lower_than_target_price(
                products=valid_keywords_products, target_price=target_price
            ),
        )
        logger.info(note_message)

    else:
        logger.info(f"Found competitor: {min_price_product.seller.shop_name}")

        # Check mode 2: If already lower than competitor, don't update
        if check_mode == "2":
            # Get current price from cached_row or API
            product_id = extract_product_id_from_product_link(cached_row.Product_link)
            current_price = itemku_api.get_product_price(product_id) 
            
            if current_price and current_price < min_price_product.price:
                logger.info(
                    f"Mode 2: Current price ({current_price}) "
                    f"already lower than competitor ({min_price_product.price}). "
                    f"No update needed."
                )
                note_message = (
                    f"Giá đã tốt hơn đối thủ, không cần cập nhật! "
                    f"Current={current_price}, "
                    f"Competitor={min_price_product.price} "
                    f"({min_price_product.seller.shop_name})"
                )
                update_cache_note(cached_row, note_message)
                return

        # Calculate new competitive price
        logger.info(f"Update price by price of {min_price_product.seller.shop_name}")
        
        target_price = calculate_competitive_price(
            cached_row=cached_row,
            min_price=min_price,
            compare_price=min_price_product.price,
        )

        update_product_price(
            product_id=extract_product_id_from_product_link(
                product_link=cached_row.Product_link
            ),
            target_price=target_price,
        )

        note_message, last_update_message = update_with_comparing_seller_message(
            price=target_price,
            price_min=min_price,
            price_max=max_price,
            comparing_price=min_price_product.price,
            comparing_seller=min_price_product.seller.shop_name,
            lower_min_price_products=__filter_lower_than_target_price(
                products=valid_keywords_products, target_price=target_price
            ),
        )
        logger.info(note_message)

    # Update cache
    if note_message:
        update_cache_note(cached_row, note_message, last_update_message)


def no_check_product_compare_flow(
    cached_row: CachedRow,
):
    logger.info(f"Processing for {cached_row.Product_name}")
    min_price = cached_row.min_price_value
    max_price = cached_row.max_price_value

    target_price = update_by_min_price_or_max_price(
        cached_row=cached_row,
        min_price=min_price,
        max_price=None,
    )

    note_message, last_update_message = update_with_min_price_message(
        price=target_price,
        price_min=min_price,
        price_max=max_price,
    )

    logger.info(note_message)
    
    # Update cache instead of product.update()
    update_cache_note(cached_row, note_message, last_update_message)


def process(
    sb,
    cached_row: CachedRow,
):
    check_mode = cached_row.CHECK_PRODUCT_COMPARE
    
    if check_mode != "0":
        logger.info(f"Mode {check_mode}: Compare product flow")
        check_product_compare_flow(sb, cached_row, check_mode)
    else:
        logger.info("Mode 0: No comparison, updating by min price")
        no_check_product_compare_flow(cached_row)