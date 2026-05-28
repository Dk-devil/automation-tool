#image.py
import torch
import cv2
import numpy as np
import easyocr
import json
import re
from typing import List, Dict, Tuple, Optional
from dataclasses import dataclass, field
from functools import lru_cache
from collections import defaultdict
import matplotlib.pyplot as plt
import matplotlib.patches as patches


@dataclass
class InvoiceConfig:
    """Configuration for invoice analysis"""
    horizontal_threshold: int = 25
    vertical_threshold: int = 75
    confidence_threshold: float = 0.3
    max_cache_size: int = 1024
    min_key_length: int = 2
    table_min_headers: int = 4


class PatternManager:
    """Manages and caches pattern matching operations"""

    def __init__(self):
        self.value_patterns = self._initialize_patterns()
        self._compiled_patterns = self._compile_patterns()
        self._match_cache = {}

    def _initialize_patterns(self) -> Dict[str, List[str]]:
        """Initialize all regex patterns"""
        return {
            'invoice_no': [
                r'INV-\d+',
                r'\d{4,}',
                r'[A-Z]{2,}-\d+',
                r'\d+-\d+',
                r'[A-Z0-9]{3,}-[A-Z0-9]{3,}',
                 r'#\d{3,}'
            ],
            'invoice_date': [
                r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}',
                r'\d{1,2}\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*,?\s*\d{2,4}',
                r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},?\s+\d{2,4}',
                r'\d{4}-\d{2}-\d{2}',
                r'\d{1,2}-[A-Z]{3}-\d{2,4}',
                r'\d{2}\.\d{2}\.\d{4}'
            ],
            'exp_inv_date': [
                r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}',
                r'\d{1,2}\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*,?\s*\d{2,4}',
                r'\d{4}-\d{2}-\d{2}',
                r'\d{1,2}-[A-Z]{3}-\d{2,4}',
                r'\d{2}\.\d{2}\.\d{4}'
            ],
            'due_date': [
                r'\d{1,2}-[A-Z]{3}-\d{2,4}',
                r'\d{1,2}[-/]\d{1,2}[-/]\d{2,4}',
                r'\d{4}-\d{2}-\d{2}',
            ],
            'mobile': [
                r'\+?\d{1,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}',
                r'\(\d{3}\)\s?\d{3}-\d{4}',
                r'\d{10,}',
                r'\+\d{1,4}\s?\d{6,}'
            ],
            'Tel': [
                r'\+?\d{1,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}',
                r'\(\d{3}\)\s?\d{3}-\d{4}',
                r'\d{10,}',
                r'\+\d{1,4}\s?\d{6,}'
            ],
            'email': [
                r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}'
            ],
            'total': [
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?',
                r'INR\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'USD\s?\d+(?:,\d{3})*(?:\.\d{2})?'
            ],
            'subtotal': [
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?',
                r'INR\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'USD\s?\d+(?:,\d{3})*(?:\.\d{2})?'
            ],
            'tax': [
                r'\d+(?:\.\d{1,2})?%',
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?'
            ],
            'qty': [
                r'^\d+(?:\.\d{1,2})?$',
                r'^\d+\s*(pcs?|pieces?|units?|nos?)?$'
            ],
            'rate': [
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?'
            ],
            'amount': [
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?',
                r'INR\s?\d+(?:,\d{3})*(?:\.\d{2})?'
            ],
            'price': [
                r'\$\s?\d+(?:,\d{3})*(?:\.\d{2})?',
                r'\d+(?:,\d{3})*(?:\.\d{2})?\s?\$?',
                r'INR\s?\d+(?:,\d{3})*(?:\.\d{2})?'
            ],
            'export_invoice_id': [
                r'\d{8,}',
                r'[A-Z0-9]{8,}'
            ],
            'tracking_number': [
                r'[A-Z0-9]{8,}',
                r'\d{10,}'
            ],
            'account_no': [
                r'\d{4,}',
                r'[A-Z0-9]{4,}'
            ]
        }

    def _compile_patterns(self) -> Dict[str, List]:
        """Compile all regex patterns for better performance"""
        compiled = {}
        for key, patterns in self.value_patterns.items():
            compiled[key] = [re.compile(p, re.IGNORECASE) for p in patterns]
        return compiled

    def matches_value_pattern(self, text: str, key_type: str) -> Tuple[bool, float]:
        """Check if text matches pattern with caching"""
        cache_key = (text, key_type)
        if cache_key in self._match_cache:
            return self._match_cache[cache_key]

        if key_type not in self._compiled_patterns:
            result = (False, 0.0)
            self._match_cache[cache_key] = result
            return result

        patterns = self._compiled_patterns[key_type]
        max_confidence = 0.0

        for i, pattern in enumerate(patterns):
            if pattern.search(text.strip()):
                confidence = 1.0 - (i * 0.1)
                max_confidence = max(max_confidence, confidence)

        result = (max_confidence > 0, max_confidence)
        self._match_cache[cache_key] = result
        return result

class RegionGrouper:
    """Optimized region grouping with O(n log n) complexity"""

    def __init__(self, config: InvoiceConfig):
        self.config = config


    def group_text_by_regions(self, extracted_data: List[Dict]) -> Dict[str, List[Dict]]:
        """
        Optimized region grouping - O(n log n) instead of O(n²)
        """
        if not extracted_data:
            return {}

        # Sort once by Y coordinate - O(n log n)
        sorted_by_y = sorted(extracted_data, key=lambda x: x['center'][1])

        # Pretty print sorted_by_y
        for obj in sorted_by_y:
            pass
        # Group by Y proximity - O(n)
        horizontal_groups = self._group_by_coordinate(
            sorted_by_y,
            self.config.horizontal_threshold,
            coord_index=1
        )

        # For each horizontal group, group by X proximity
        final_regions = {}
        region_counter = 0

        for h_group in horizontal_groups:
            # Sort by X coordinate
            sorted_by_x = sorted(h_group, key=lambda x: x['center'][0])

            # Group by X proximity
            vertical_groups = self._group_by_coordinate(
                sorted_by_x,
                self.config.vertical_threshold,
                coord_index=0
            )

            for v_group in vertical_groups:
                sorted_group = sorted(v_group, key=lambda x: (x['center'][1], x['center'][0]))
                final_regions[f'region_{region_counter}'] = sorted_group
                region_counter += 1

        # Pretty print final grouped regions
        if not final_regions:
            pass
        else:
            for region_name, items in final_regions.items():
                for obj in items:
                    pass

        # Also return it as usual
        return final_regions


    def _group_by_coordinate(self, sorted_data: List[Dict],
                            threshold: int, coord_index: int) -> List[List[Dict]]:
        """
        Group elements by coordinate proximity - O(n) linear pass
        """
        if not sorted_data:
            return []

        groups = []
        current_group = [sorted_data[0]]
        last_coord = sorted_data[0]['center'][coord_index]

        for item in sorted_data[1:]:
            current_coord = item['center'][coord_index]

            # Check gap from last item in current group
            if abs(current_coord - last_coord) <= threshold:
                current_group.append(item)
                last_coord = current_coord
            else:
                groups.append(current_group)
                current_group = [item]
                last_coord = current_coord

        # Add last group
        if current_group:
            groups.append(current_group)

        return groups


class KeyMemoryMap:
    """Manages key memory mapping with efficient lookups"""

    def __init__(self):
        self.key_memory_map = self._initialize_key_map()
        self.key_lookup = self._build_reverse_lookup()
        self.compound_key_patterns = self._initialize_compound_patterns()
        self._key_check_cache = {}

    def _initialize_key_map(self) -> Dict[str, List[str]]:
        """Initialize key memory mapping"""
        return {
            #'invoice': ['INVOICE', 'Invoice', 'invoice'],
            'invoice_no': ['INVOICE NO', 'Invoice No', 'invoice no', 'Invoice Number'],
            'invoice_date': ['Invoice Date', 'INVOICE DATE', 'invoice date', 'DATE', 'Date'],
            'due_date': ['Due Date', 'DUE DATE', 'due date'],
            'exp_inv_date': ['EXP INV DATE', 'exp inv date'],
            'Date': ['Date', 'DATE'],
            'export_invoice_id': ['EXPORT INVOICE ID', 'export invoice id', 'EXPORT INVOICE', 'Export Invoice','ID'],
            'ship_from': ['SHIP FROM', 'ship from'],
            'ship_to': ['SHIP TO', 'ship to'],
            'bill_to': ['BILL TO', 'bill to', 'Bill To'],
            'final_destination': ['FINAL DESTINATION', 'final destination'],
            'issued_to': ['ISSUED TO', 'issued to'],
            'pay_to': ['PAY TO', 'pay to'],
            'Company_Name': ['Company Name'],
            'Name': ['name', 'Name', 'NAME'],
            'mobile': ['Mobile', 'MOBILE', 'mobile', 'Tel', 'TEL', 'tel', 'Phone','mobile no.'],
            'email': ['Email', 'EMAIL', 'email', 'E-mail'],
            'address': ['Address', 'ADDRESS', 'address'],
            'subtotal': ['Sub-Total', 'SUBTOTAL', 'subtotal', 'Subtotal', 'Sub Total'],
            'account': ['Account', 'account', 'ACCOUNT'],
            'total': ['Total', 'TOTAL', 'total', 'GRAND TOTAL(INR)', 'Grand Total'],
            'tax': ['Tax', 'TAX', 'tax', 'tax%', 'Tax%'],
            'amount': ['Amount', 'AMOUNT', 'amount'],
            'balance_due': ['Balance Due', 'BALANCE DUE', 'balance due'],
            'paid': ['Paid', 'PAID', 'paid'],
            'price': ['price', 'PRIZE', 'Item Prize', 'ItemPrize'],
            'description': ['Description', 'DESCRIPTION', 'description','DESCRIPTIO N'],
            'item': ['Item', 'ITEM', 'item'],
            'qty': ['Qty', 'QTY', 'qty', 'Quantity', 'QUANTITY', 'OTY', 'oty'],
            'rate': ['Rate', 'RATE', 'rate', 'Unit Price', 'UNIT PRICE'],
            'UOM': ['UOM', 'uom'],
            # FIXED: Only use complete multi-word phrases to avoid false matches
            'unit_value': ['UNIT_VALUE', 'Unit_Value', 'unit_value'],
            'Harmonized_code': ['Harmonized_Code', 'HARMONIZED_CODE', 'harmonized_code'],
            'extended_value': ['Extended_Value', 'EXTENDED_VALUE', 'extended_value'],
            'customer_po': ['CUSTOMER PO', 'customer po', 'Customer PO'],
            'order_number': ['ORDER NUMBER', 'order number', 'Order Number'],
            'ship_to_contact': ['SHIP TO_CONTACT', 'ship to_contact'],
            'months': ['Months', 'MONTHS', 'months'],
            'No': ['No', 'NO','no'],
            'freight_terms': ['Freight terms', 'FREIGHT TERMS', 'freight terms','Froight terms'],
            'payment_instructions': ['Payment Instructions', 'PAYMENT INSTRUCTIONS', 'payment instructions'],
            'Account_Holder': ['Account Holder','Account Name', 'ACCOUNT NAME', 'account name'],
            'Account_no': ['Account No', 'ACCOUNT NO', 'account no','Account Number'],
            'authorized_signatory': ['Authorized Signatory', 'AUTHORIZED SIGNATORY', 'authorized signatory'],
            'pay_term': ['Pay term', 'PAY TERM', 'pay term'],
            'Administrator':['Administrator'],
            'Bank Name':['Bank Name'],
            'Term and Conditions':['Term and Conditions'],
            'Freight carriers':['FRFIGHT CARRIFRS','frfight carrifrs'],
            'tracking_number': ['TRACKING NUMBER', 'tracking number', 'Tracking Number']
        }

    def _build_reverse_lookup(self) -> Dict[str, str]:
        """Build reverse mapping for O(1) lookups"""
        lookup = {}
        for standard_key, variations in self.key_memory_map.items():
            for variation in variations:
                lookup[variation.lower()] = standard_key
        return lookup

    def _initialize_compound_patterns(self) -> Dict[str, List[List[str]]]:
        """Initialize compound key patterns - ONLY for multi-word keys"""
        return {
            'ship_to_contact': [
                ['shipto', 'contact']
            ],
            'export_invoice_id': [
                ['export invoice', 'id'],
                ['exp', 'invoice', 'id']
            ],

            'unit_value': [
                ['unit', 'value'],
                ['unt', 'value'],
                ['unit', 'val']
            ],
            'extended_value': [
                ['extended', 'value'],
                ['extended', 'val'],
                ['ext', 'value']
            ],
            'harmonized_code': [
                ['harmonized', 'code'],
                ['harmonised', 'code'],
                ['harm', 'code']
            ],
            'bill_to_address': [
                ['bill', 'to', 'address'],
                ['bill to', 'address']
            ],
            'pay_to_address': [
                ['pay', 'to', 'address'],
                ['pay to', 'address']
            ]
            # REMOVED: unit_value, harmonized_code, extended_value patterns
            # These should only match as complete phrases in is_potential_key()
        }

    @lru_cache(maxsize=512)
    def is_potential_key(self, text: str) -> Tuple[bool, Optional[str]]:
        """Check if text is potential key with caching - STRICT EXACT MATCHING ONLY"""
        cleaned_text = text.strip()
        text_lower = cleaned_text.lower()

        # Priority 1: Check exact match (most reliable)
        if text_lower in self.key_lookup:
            return True, self.key_lookup[text_lower]

        # Priority 2: Check colon separator (e.g., "SHIP TO:")
        if ':' in cleaned_text:
            key_part = cleaned_text.split(':')[0].strip().lower()
            if key_part in self.key_lookup:
                return True, self.key_lookup[key_part]
            # Even if not in lookup, text with colon is likely a key
            return True, key_part.replace(' ', '_')

        # Priority 3: REMOVED partial matching to prevent false positives
        # No more substring matching like "code" in "POSTAL CODE 13136"

        return False, None


class RegionAnalyzer:
    """Analyzes region content and relationships"""

    def __init__(self, key_map: KeyMemoryMap, pattern_mgr: PatternManager, config: InvoiceConfig):
        self.key_map = key_map
        self.pattern_mgr = pattern_mgr
        self.config = config
        self._analysis_cache = {}

    def _has_colon_pairs(self, region_text: List[str]) -> bool:
        for text in region_text:
            if ':' in text:
                parts = text.split(':', 1)
                if len(parts) == 2:
                    key_part = parts[0].strip()
                    value_part = parts[1].strip()
                    is_key, _ = self.key_map.is_potential_key(key_part)
                    if is_key and value_part:
                        return True
        return False

    def analyze_region_content(self, region_text: List[str]) -> Dict[str, any]:
        cache_key = tuple(region_text)
        if cache_key in self._analysis_cache:
            return self._analysis_cache[cache_key]

        has_colon_pairs = self._has_colon_pairs(region_text)
        keys, values = [], []

        # Step 1: Identify individual keys or values
        for text in region_text:
            is_key, standard_key = self.key_map.is_potential_key(text)
            if is_key:
                keys.append(standard_key if standard_key else text.lower().replace(' ', '_'))
            else:
                values.append(text)

        keys = list(dict.fromkeys(keys))
        # Step 2: Normal compound-key check (existing logic)
        compound_analysis = {'has_compounds': False, 'compounds': [], 'individual_keys': keys}
        if len(region_text) <= 3 and len(keys) == 0:
            compound_analysis = self.check_compound_key_in_region(region_text)
            if compound_analysis['has_compounds']:
                keys = [comp['compound_key'] for comp in compound_analysis['compounds']]
                values = [t for t in region_text if not any(t.lower() in c['matched_text'] for c in compound_analysis['compounds'])]

        # ✅ Step 3: New — try compounding orphan values into standard key
        if len(keys) == 0 and 2 <= len(values) <= 3:
            joined_val = '_'.join(v.lower().strip().replace(' ', '_') for v in values)
            normalized_joined_val = joined_val.strip()

            # Check if it's a known key or compound pattern
            if (
                normalized_joined_val in self.key_map.key_memory_map.keys()
                or normalized_joined_val in self.key_map.compound_key_patterns.keys()
            ):
                # Treat this region as a header with one compound key
                keys = [normalized_joined_val]
                values = []
                compound_analysis = {
                    'has_compounds': True,
                    'compounds': [{'compound_key': normalized_joined_val, 'pattern': [v.lower() for v in values]}],
                    'individual_keys': [],
                    'should_use_tokenization': False
                }

        # Step 4: Extract semantic headers (existing)
        semantic_headers = self._extract_semantic_headers(keys, region_text)

        analysis = {
            'keys': keys,
            'values': values,
            'num_keys': len(keys),
            'num_values': len(values),
            'total_items': len(region_text),
            'has_colon_pairs': has_colon_pairs,
            'is_orphan_keys': len(keys) > 0 and len(values) == 0 and not has_colon_pairs,
            'is_orphan_values': len(values) > 0 and len(keys) == 0 and not has_colon_pairs,
            'is_mixed': len(keys) > 0 and len(values) > 0 and not has_colon_pairs,
            'is_single_orphan_key': len(keys) == 1 and len(values) == 0 and not has_colon_pairs,
            'is_single_orphan_value': len(values) == 1 and len(keys) == 0 and not has_colon_pairs,
            'is_double_orphan_key': len(keys) == 2 and len(values) == 0 and not has_colon_pairs,
            'is_simple_key_value_colon': len(keys) == 1 and len(values) == 1 and any(':' in text for text in region_text),
            'has_compound_keys': compound_analysis['has_compounds'],
            'compound_analysis': compound_analysis,
            'semantic_headers': semantic_headers
        }

        self._analysis_cache[cache_key] = analysis
        return analysis

    def _extract_semantic_headers(self, identified_keys: List[str], region_text: List[str]) -> List[str]:
        if len(identified_keys) == 0:
            return []
        elif len(identified_keys) == 1:
            return identified_keys
        elif len(identified_keys) == 2 and len(region_text) <= 3:
            key1, key2 = identified_keys
            potential_compound = f"{key1}_{key2}"
            for compound_key in self.key_map.compound_key_patterns.keys():
                if (key1 in compound_key and key2 in compound_key) or potential_compound == compound_key:
                    return [compound_key]
            return [potential_compound]
        else:
            return identified_keys

    def check_compound_key_in_region(self, region_text_list: List[str]) -> Dict:
        full_text = ' '.join(region_text_list).lower().strip()
        normalized_tokens = full_text.split()
        compound_matches, individual_keys = [], []

        for compound_key, patterns in self.key_map.compound_key_patterns.items():
            for pattern in patterns:
                pattern_lower = [p.lower() for p in pattern]
                if self._matches_token_sequence(normalized_tokens, pattern_lower):
                    compound_matches.append({
                        'compound_key': compound_key,
                        'pattern': pattern,
                        'matched_text': ' '.join(pattern)
                    })
                    break

        if not compound_matches:
            for text in region_text_list:
                is_key, standard_key = self.key_map.is_potential_key(text)
                if is_key:
                    individual_keys.append(standard_key)

        return {
            'has_compounds': len(compound_matches) > 0,
            'compounds': compound_matches,
            'individual_keys': individual_keys,
            'should_use_tokenization': len(compound_matches) > 0 or len(individual_keys) > 1
        }

    def _matches_token_sequence(self, tokens: List[str], pattern: List[str]) -> bool:
        if len(pattern) > len(tokens):
            return False
        for i in range(len(tokens) - len(pattern) + 1):
            if tokens[i:i + len(pattern)] == pattern:
                return True
        return False

    def extract_semantic_headers_from_region(self, region_text_list: List[str]) -> List[str]:
        keys = []
        for text in region_text_list:
            is_key, standard_key = self.key_map.is_potential_key(text)
            if is_key:
                keys.append(standard_key if standard_key else text.lower().replace(' ', '_'))
        return self._extract_semantic_headers(keys, region_text_list)

    def _handle_multiple_individual_keys(self, individual_keys: List[str],
                                         region_text_list: List[str]) -> List[str]:
        if len(individual_keys) == 2 and len(region_text_list) <= 3:
            key1, key2 = individual_keys
            potential_compound = f"{key1}_{key2}"
            for compound_key in self.key_map.compound_key_patterns.keys():
                if (key1 in compound_key and key2 in compound_key) or potential_compound == compound_key:
                    return [compound_key]
            return [potential_compound]
        return individual_keys




class KeyValueExtractor:
    """Extracts key-value pairs with optimized matching"""

    def __init__(self, key_map: KeyMemoryMap, pattern_mgr: PatternManager,
                 analyzer: RegionAnalyzer, config: InvoiceConfig):
        self.key_map = key_map
        self.pattern_mgr = pattern_mgr
        self.analyzer = analyzer
        self.config = config
    def extract_key_value_pairs_from_regions(self, regions: Dict[str, List[Dict]]) -> Tuple[Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, List, List]:
        """
        Extract key-value pairs based on new use cases
        Returns: (invoice_info, company_info, contact_info, financial_info, item_info,
                  shipping_info, payment_info, signature_info, table_data, other_extracted_data,
                  unpaired_keys, unpaired_values)  # ← REMOVED all_unpaired_text
        """
        # Initialize result dictionaries
        result_groups = {
            'invoice_info': {},
            'company_info': {},
            'contact_info': {},
            'financial_info': {},
            'item_info': {},
            'shipping_info': {},
            'payment_info': {},
            'signature_info': {},
            'table_data': {},
            'other_extracted_data': {}
        }

        # Initialize unpaired tracking
        unpaired_keys = []
        unpaired_values = []
       
        # Define key groups
        key_to_group = self._build_key_to_group_mapping()

        # Processing state
        region_keys = sorted(regions.keys(), key=lambda x: int(x.split('_')[1]))
        processed_regions = set()
        used_values = set()
        paired_regions = set()

        i = 0
        while i < len(region_keys):
            region_name = region_keys[i]

            if region_name in processed_regions or region_name in paired_regions:
                i += 1
                continue

            region_items = regions[region_name]
            region_text = [item['text'].strip() for item in region_items if item['text'].strip()]

            if not region_text:
                i += 1
                continue

            # Filter miscellaneous text
            filtered_text = [t for t in region_text if not self._is_miscellaneous_text(t)]
            if not filtered_text:
                processed_regions.add(region_name)
                i += 1
                continue

           

            region_analysis = self.analyzer.analyze_region_content(filtered_text)
            region_was_paired = False
            region_unpaired_keys = []

            # PRIORITY 1: UseCase 01 - Handle colon pairs FIRST
            if region_analysis['has_colon_pairs']:
                success, region_unpaired_keys = self._handle_usecase_01(
                    filtered_text, result_groups, key_to_group, used_values
                )
                if success:                    
                    if region_unpaired_keys:
                        unpaired_keys.append({
                            'region': region_name,
                            'keys': region_unpaired_keys,
                            'text': filtered_text
                        })
                    
                    processed_regions.add(region_name)
                    region_was_paired = True
                    i += 1
                    continue

            success, region_unpaired_keys = self._handle_usecase_06_one_key_one_value(
                filtered_text, region_analysis, result_groups, key_to_group, used_values
            )
            if success:                
                if region_unpaired_keys:
                    unpaired_keys.append({
                        'region': region_name,
                        'keys': region_unpaired_keys,
                        'text': filtered_text
                    })
                
                processed_regions.add(region_name)
                region_was_paired = True
                i += 1
                continue

            # PRIORITY 2: Check for table detection (UseCase 05)
            is_table, header_regions, data_start_idx = self._detect_table(
                i, region_keys, regions, processed_regions
            )

            if is_table:
                skip_count = self._process_table(
                    region_name, header_regions, data_start_idx,
                    region_keys, regions, processed_regions,
                    used_values, result_groups
                )
               
                
                region_was_paired = True
                i += skip_count
                continue

            # UseCase 02: One key with multiple values in same region
            success, region_unpaired_keys = self._handle_usecase_02(
                filtered_text, region_analysis, result_groups, key_to_group, used_values
            )
            if success:   
                if region_unpaired_keys:
                    unpaired_keys.append({
                        'region': region_name,
                        'keys': region_unpaired_keys,
                        'text': filtered_text
                    })
                
                processed_regions.add(region_name)
                region_was_paired = True
                i += 1
                continue

            # UseCase 03: Single orphan key - check neighbors
            if region_analysis['is_single_orphan_key']:
                if self._handle_usecase_03_single_key(
                    i, region_keys, regions, region_analysis,
                    processed_regions, paired_regions, used_values,
                    result_groups, key_to_group
                ):             
                    processed_regions.add(region_name)
                    region_was_paired = True
                    i += 1
                    continue

            # UseCase 03: Single orphan value - check neighbors
            if region_analysis['is_single_orphan_value']:
                if self._handle_usecase_03_single_value(
                    i, region_keys, regions, region_analysis,
                    processed_regions, paired_regions, used_values,
                    result_groups, key_to_group
                ):                    
                    
                    processed_regions.add(region_name)
                    region_was_paired = True
                    i += 1
                    continue

            # UseCase 04: Multiple orphan keys - check neighbors
            if region_analysis['is_orphan_keys'] and region_analysis['num_keys'] >= 2:
                if self._handle_usecase_04_multiple_keys(
                    i, region_keys, regions, region_analysis,
                    processed_regions, paired_regions, used_values,
                    result_groups, key_to_group
                ):
                   
                    
                    processed_regions.add(region_name)
                    region_was_paired = True
                    i += 1
                    continue

            # UseCase 04: Multiple orphan values - check neighbors
            if region_analysis['is_orphan_values'] and region_analysis['num_values'] >= 2:
                if self._handle_usecase_04_multiple_values(
                    i, region_keys, regions, region_analysis,
                    processed_regions, paired_regions, used_values,
                    result_groups, key_to_group
                ):
                   
                    
                    processed_regions.add(region_name)
                    region_was_paired = True
                    i += 1
                    continue

            # If no use case matched, collect unpaired items
            if not region_was_paired:
                if region_analysis['is_orphan_keys'] and region_analysis['keys']:
                    unpaired_keys.append({
                        'region': region_name,
                        'keys': region_analysis['keys'],
                        'text': filtered_text
                    })

                if region_analysis['is_orphan_values'] and region_analysis['values']:
                    unpaired_values.append({
                        'region': region_name,
                        'values': region_analysis['values'],
                        'text': filtered_text
                    })

            i += 1

        for item in unpaired_keys:
            pass
        for item in unpaired_values:
            pass
       
        return (
            result_groups['invoice_info'],
            result_groups['company_info'],
            result_groups['contact_info'],
            result_groups['financial_info'],
            result_groups['item_info'],
            result_groups['shipping_info'],
            result_groups['payment_info'],
            result_groups['signature_info'],
            result_groups['table_data'],
            result_groups['other_extracted_data'],
            unpaired_keys,
            unpaired_values
           
        )
    

    def _handle_usecase_01(self, filtered_text: List[str], result_groups: Dict,
                  key_to_group: Dict, used_values: set) -> Tuple[bool, List[str]]:
        """
        UseCase 01: Region with text containing colon
        Handles BOTH:
        1. Simple colon pairs: "Tel: 123456"
        2. Keys with multiple values until next key: "SHIP TO:" followed by address lines
        Returns: (success, unpaired_keys_in_region)
        """
        found_match = False
        current_key = None
        current_values = []
        unpaired_keys_in_region = []  # ✅ ADD THIS

        for text in filtered_text:
            # Check if text contains colon
            if ':' in text:
                # Save previous key-value pair if exists
                if current_key and current_values:
                    combined_value = ' '.join(current_values)
                    self._assign_to_group(current_key, combined_value, result_groups, key_to_group)
                    used_values.update(current_values)
                    found_match = True
                    current_values = []
                elif current_key and not current_values:  # ✅ ADD THIS
                    unpaired_keys_in_region.append(current_key)

                # Split by colon
                parts = text.split(':', 1)
                if len(parts) == 2:
                    key_part = parts[0].strip()
                    value_part = parts[1].strip()

                    # Check if left part is a key
                    is_key, standard_key = self.key_map.is_potential_key(key_part)

                    if is_key:
                        final_key = standard_key if standard_key else key_part.lower().replace(' ', '_')

                        # If value part exists, it's a simple colon pair
                        if value_part:
                            self._assign_to_group(final_key, value_part, result_groups, key_to_group)
                            used_values.add(value_part)
                            found_match = True
                            current_key = None  # Reset since we paired immediately
                        else:
                            # Key with colon but no value - expect values in next lines
                            current_key = final_key
                            current_values = []
            else:
                # Text without colon
                is_key, standard_key = self.key_map.is_potential_key(text)

                if is_key:
                    # Save previous key-value pair if exists
                    if current_key and current_values:
                        combined_value = ' '.join(current_values)
                        self._assign_to_group(current_key, combined_value, result_groups, key_to_group)
                        used_values.update(current_values)
                        found_match = True
                    elif current_key and not current_values:  # ✅ ADD THIS
                        unpaired_keys_in_region.append(current_key)

                    # Start new key (without colon)
                    current_key = standard_key if standard_key else text.lower().replace(' ', '_')
                    current_values = []
                else:
                    # It's a value - add to current key
                    if current_key:
                        current_values.append(text)

        # Save last key-value pair if exists
        if current_key and current_values:
            combined_value = ' '.join(current_values)
            self._assign_to_group(current_key, combined_value, result_groups, key_to_group)
            used_values.update(current_values)
            found_match = True
        elif current_key and not current_values:  # ✅ ADD THIS
            unpaired_keys_in_region.append(current_key)

        return found_match, unpaired_keys_in_region  # ✅ CHANGE THIS LINE 
    def _handle_usecase_02(self, filtered_text: List[str], region_analysis: Dict,
                      result_groups: Dict, key_to_group: Dict, used_values: set) -> Tuple[bool, List[str]]:
        """
        UseCase 02: One key with multiple values in same region
        Collect all values after key until another key is encountered
        Returns: (success, unpaired_keys_in_region)
        """
        if region_analysis['num_keys'] < 1 or region_analysis['num_values'] < 1:
            return False, []  # ✅ Return tuple

        current_key = None
        current_values = []
        found_match = False
        unpaired_keys_in_region = []  # ✅ Track unpaired keys

        for text in filtered_text:
            is_key, standard_key = self.key_map.is_potential_key(text)

            if is_key:
                # Save previous key-value pair if exists
                if current_key and current_values:
                    combined_value = ' '.join(current_values)
                    self._assign_to_group(current_key, combined_value, result_groups, key_to_group)
                    used_values.update(current_values)
                    found_match = True
                elif current_key and not current_values:  # ✅ Key with no values
                    unpaired_keys_in_region.append(current_key)

                # Start new key
                current_key = standard_key if standard_key else text.lower().replace(' ', '_')
                current_values = []
            else:
                # Add value to current key
                if current_key:
                    current_values.append(text)

        # Save last key-value pair
        if current_key and current_values:
            combined_value = ' '.join(current_values)
            self._assign_to_group(current_key, combined_value, result_groups, key_to_group)
            used_values.update(current_values)
            found_match = True
        elif current_key and not current_values:  # ✅ Last key with no values
            unpaired_keys_in_region.append(current_key)

        return found_match, unpaired_keys_in_region  # ✅ Return tuple

    def _handle_usecase_03_single_key(self, current_idx: int, region_keys: List[str],
                                     regions: Dict, region_analysis: Dict,
                                     processed_regions: set, paired_regions: set,
                                     used_values: set, result_groups: Dict,
                                     key_to_group: Dict) -> bool:
        """
        UseCase 03: Single orphan key - check neighbors for single value
        If both neighbors have single values, use compatibility matching
        """
        current_key = region_analysis['keys'][0]
        prev_idx = current_idx - 1
        next_idx = current_idx + 1

        prev_region = region_keys[prev_idx] if prev_idx >= 0 else None
        next_region = region_keys[next_idx] if next_idx < len(region_keys) else None

        # Get neighbor analyses (only if not already paired)
        prev_analysis = None
        next_analysis = None

        if prev_region and prev_region not in paired_regions and prev_region not in processed_regions:
            prev_text = [item['text'].strip() for item in regions[prev_region] if item['text'].strip()]
            prev_text = [t for t in prev_text if not self._is_miscellaneous_text(t)]
            if prev_text:
                prev_analysis = self.analyzer.analyze_region_content(prev_text)

        if next_region and next_region not in paired_regions and next_region not in processed_regions:
            next_text = [item['text'].strip() for item in regions[next_region] if item['text'].strip()]
            next_text = [t for t in next_text if not self._is_miscellaneous_text(t)]
            if next_text:
                next_analysis = self.analyzer.analyze_region_content(next_text)

        # Case 1: Only one neighbor has single value
        if prev_analysis and prev_analysis['is_single_orphan_value'] and not (next_analysis and next_analysis['is_single_orphan_value']):
            value = prev_analysis['values'][0]
            self._assign_to_group(current_key, value, result_groups, key_to_group)
            used_values.add(value)
            paired_regions.add(prev_region)
            return True

        if next_analysis and next_analysis['is_single_orphan_value'] and not (prev_analysis and prev_analysis['is_single_orphan_value']):
            value = next_analysis['values'][0]
            self._assign_to_group(current_key, value, result_groups, key_to_group)
            used_values.add(value)
            paired_regions.add(next_region)
            return True

        # Case 2: Both neighbors have single values - use compatibility
        if prev_analysis and prev_analysis['is_single_orphan_value'] and next_analysis and next_analysis['is_single_orphan_value']:
            prev_value = prev_analysis['values'][0]
            next_value = next_analysis['values'][0]

            # Check compatibility
            prev_compatible = self._check_compatibility(current_key, prev_value)
            next_compatible = self._check_compatibility(current_key, next_value)

            if next_compatible > prev_compatible:
                self._assign_to_group(current_key, next_value, result_groups, key_to_group)
                used_values.add(next_value)
                paired_regions.add(next_region)
                return True
            
            elif prev_compatible > 0:
                self._assign_to_group(current_key, prev_value, result_groups, key_to_group)
                used_values.add(prev_value)
                paired_regions.add(prev_region)
                return True

        return False

    def _handle_usecase_03_single_value(self, current_idx: int, region_keys: List[str],
                                       regions: Dict, region_analysis: Dict,
                                       processed_regions: set, paired_regions: set,
                                       used_values: set, result_groups: Dict,
                                       key_to_group: Dict) -> bool:
        """
        UseCase 03: Single orphan value - check neighbors for single key
        If both neighbors have single keys, use compatibility matching
        """
        current_value = region_analysis['values'][0]
        prev_idx = current_idx - 1
        next_idx = current_idx + 1

        prev_region = region_keys[prev_idx] if prev_idx >= 0 else None
        next_region = region_keys[next_idx] if next_idx < len(region_keys) else None

        # Get neighbor analyses (only if not already paired)
        prev_analysis = None
        next_analysis = None

        if prev_region and prev_region not in paired_regions and prev_region not in processed_regions:
            prev_text = [item['text'].strip() for item in regions[prev_region] if item['text'].strip()]
            prev_text = [t for t in prev_text if not self._is_miscellaneous_text(t)]
            if prev_text:
                prev_analysis = self.analyzer.analyze_region_content(prev_text)

        if next_region and next_region not in paired_regions and next_region not in processed_regions:
            next_text = [item['text'].strip() for item in regions[next_region] if item['text'].strip()]
            next_text = [t for t in next_text if not self._is_miscellaneous_text(t)]
            if next_text:
                next_analysis = self.analyzer.analyze_region_content(next_text)

        # Case 1: Only one neighbor has single key
        if prev_analysis and prev_analysis['is_single_orphan_key'] and not (next_analysis and next_analysis['is_single_orphan_key']):
            key = prev_analysis['keys'][0]
            self._assign_to_group(key, current_value, result_groups, key_to_group)
            used_values.add(current_value)
            paired_regions.add(prev_region)
            return True

        if next_analysis and next_analysis['is_single_orphan_key'] and not (prev_analysis and prev_analysis['is_single_orphan_key']):
            key = next_analysis['keys'][0]
            self._assign_to_group(key, current_value, result_groups, key_to_group)
            used_values.add(current_value)
            paired_regions.add(next_region)
            return True

        # Case 2: Both neighbors have single keys - use compatibility
        if prev_analysis and prev_analysis['is_single_orphan_key'] and next_analysis and next_analysis['is_single_orphan_key']:
            prev_key = prev_analysis['keys'][0]
            next_key = next_analysis['keys'][0]

            # Check compatibility
            prev_compatible = self._check_compatibility(prev_key, current_value)
            next_compatible = self._check_compatibility(next_key, current_value)

            if next_compatible > prev_compatible:
                self._assign_to_group(next_key, current_value, result_groups, key_to_group)
                used_values.add(current_value)
                paired_regions.add(next_region)
                return True
            elif prev_compatible > 0:
                self._assign_to_group(prev_key, current_value, result_groups, key_to_group)
                used_values.add(current_value)
                paired_regions.add(prev_region)
                return True

        return False

    def _handle_usecase_04_multiple_keys(self, current_idx: int, region_keys: List[str],
                                        regions: Dict, region_analysis: Dict,
                                        processed_regions: set, paired_regions: set,
                                        used_values: set, result_groups: Dict,
                                        key_to_group: Dict) -> bool:
        """
        UseCase 04: Multiple orphan keys - check neighbors for matching count of values
        """
        current_keys = region_analysis['keys']
        num_keys = len(current_keys)
        prev_idx = current_idx - 1
        next_idx = current_idx + 1

        prev_region = region_keys[prev_idx] if prev_idx >= 0 else None
        next_region = region_keys[next_idx] if next_idx < len(region_keys) else None

        # Check previous region (if not paired)
        if prev_region and prev_region not in paired_regions and prev_region not in processed_regions:
            prev_text = [item['text'].strip() for item in regions[prev_region] if item['text'].strip()]
            prev_text = [t for t in prev_text if not self._is_miscellaneous_text(t)]
            if prev_text:
                prev_analysis = self.analyzer.analyze_region_content(prev_text)

                if prev_analysis['is_orphan_values'] and prev_analysis['num_values'] == num_keys:
                    # Match count - pair them in order
                    for i, key in enumerate(current_keys):
                        value = prev_analysis['values'][i]
                        self._assign_to_group(key, value, result_groups, key_to_group)
                        used_values.add(value)
                    paired_regions.add(prev_region)
                    return True

        # Check next region (if not paired)
        if next_region and next_region not in paired_regions and next_region not in processed_regions:
            next_text = [item['text'].strip() for item in regions[next_region] if item['text'].strip()]
            next_text = [t for t in next_text if not self._is_miscellaneous_text(t)]
            if next_text:
                next_analysis = self.analyzer.analyze_region_content(next_text)

                if next_analysis['is_orphan_values'] and next_analysis['num_values'] == num_keys:
                    # Match count - pair them in order
                    for i, key in enumerate(current_keys):
                        value = next_analysis['values'][i]
                        self._assign_to_group(key, value, result_groups, key_to_group)
                        used_values.add(value)
                    paired_regions.add(next_region)
                    return True

        return False
   
    def _handle_usecase_06_one_key_one_value(self, filtered_text: List[str],
                                     region_analysis: Dict,
                                     result_groups: Dict,
                                     key_to_group: Dict,
                                     used_values: set) -> Tuple[bool, List[str]]:
        """
        UseCase 06: One region with exactly one key and one value - pair them directly
        Returns: (success, unpaired_keys_in_region)
        """
        if region_analysis['num_keys'] != 1 or region_analysis['num_values'] != 1:
            return False, [] 

        # No colon pairs - just direct pairing
        if region_analysis['has_colon_pairs']:
            return False, [] 

        key = region_analysis['keys'][0]
        value = region_analysis['values'][0]

        self._assign_to_group(key, value, result_groups, key_to_group)
        used_values.add(value)
        return True, []  

    def _handle_usecase_04_multiple_values(self, current_idx: int, region_keys: List[str],
                                          regions: Dict, region_analysis: Dict,
                                          processed_regions: set, paired_regions: set,
                                          used_values: set, result_groups: Dict,
                                          key_to_group: Dict) -> bool:
        """
        UseCase 04: Multiple orphan values - check neighbors for matching count of keys
        """
        current_values = region_analysis['values']
        num_values = len(current_values)
        prev_idx = current_idx - 1
        next_idx = current_idx + 1

        prev_region = region_keys[prev_idx] if prev_idx >= 0 else None
        next_region = region_keys[next_idx] if next_idx < len(region_keys) else None

        # Check previous region (if not paired)
        if prev_region and prev_region not in paired_regions and prev_region not in processed_regions:
            prev_text = [item['text'].strip() for item in regions[prev_region] if item['text'].strip()]
            prev_text = [t for t in prev_text if not self._is_miscellaneous_text(t)]
            if prev_text:
                prev_analysis = self.analyzer.analyze_region_content(prev_text)

                if prev_analysis['is_orphan_keys'] and prev_analysis['num_keys'] == num_values:
                    # Match count - pair them in order
                    for i, key in enumerate(prev_analysis['keys']):
                        value = current_values[i]
                        self._assign_to_group(key, value, result_groups, key_to_group)
                        used_values.add(value)
                    paired_regions.add(prev_region)
                    return True

        # Check next region (if not paired)
        if next_region and next_region not in paired_regions and next_region not in processed_regions:
            next_text = [item['text'].strip() for item in regions[next_region] if item['text'].strip()]
            next_text = [t for t in next_text if not self._is_miscellaneous_text(t)]
            if next_text:
                next_analysis = self.analyzer.analyze_region_content(next_text)

                if next_analysis['is_orphan_keys'] and next_analysis['num_keys'] == num_values:
                    # Match count - pair them in order
                    for i, key in enumerate(next_analysis['keys']):
                        value = current_values[i]
                        self._assign_to_group(key, value, result_groups, key_to_group)
                        used_values.add(value)
                    paired_regions.add(next_region)
                    return True

        return False

    def _check_compatibility(self, key: str, value: str) -> float:
        """
        Check compatibility between key and value using pattern matching
        Returns confidence score (0.0 to 1.0)
        """
        matches, confidence = self.pattern_mgr.matches_value_pattern(value, key)
        return confidence if matches else 0.0

    def _build_key_to_group_mapping(self) -> Dict[str, str]:
        """Build key to group mapping"""
        key_groups = {
            'invoice_info': ['invoice_no', 'invoice_date', 'due_date', 'exp_inv_date',
                           'export_invoice_id', 'invoice', 'Date'],
            'company_info': ['ship_from', 'ship_to', 'bill_to', 'issued_to', 'pay_to',
                           'final_destination', 'Company_Name'],
            'contact_info': ['mobile', 'email', 'address', 'Tel'],
            'financial_info': ['subtotal', 'total', 'tax', 'amount', 'balance_due', 'paid', 'price'],
            'item_info': ['description', 'item', 'qty', 'rate', 'unit_price', 'extended_value',
                        'UOM', 'months', 'No'],
            'shipping_info': ['freight_carriers', 'tracking_number', 'freight_terms',
                            'customer_po', 'order_number', 'ship_to_contact',
                            'Harmonized_code'],
            'payment_info': ['payment_instructions', 'account_name', 'account_no','bank','account_holder'],
            'signature_info': ['authorized_signatory']
        }

        key_to_group = {}
        for group_name, keys in key_groups.items():
            for key in keys:
                key_to_group[key] = group_name

        return key_to_group

    def _assign_to_group(self, key: str, value: str, result_groups: Dict, key_to_group: Dict):
        """Assign key-value to appropriate group"""
        if value == "VALUE_NOT_FOUND" or not value:
            return

        if key in key_to_group:
            group_name = key_to_group[key]
            result_groups[group_name][key] = value
        else:
            # Check partial matches
            assigned = False
            for target_key, group_name in key_to_group.items():
                if target_key in key or key in target_key:
                    result_groups[group_name][key] = value
                    assigned = True
                    break

            if not assigned:
                result_groups['other_extracted_data'][key] = value


    def _is_miscellaneous_text(self, text: str) -> bool:
        """Check if text is miscellaneous"""
        misc_patterns = [
            r'\bthank\s*you\b', r'\bnote\b', r'\bnotice\b', r'\bregards\b',
            r'\bsincerely\b', r'\bbest\s*wishes\b', r'\bthanks\b',
            r'\bplease\s*note\b', r'\brimberio\b'
        ]

        text_lower = text.lower().strip()

        # Allow short alphanumeric or phone-like text even if it starts with '+'
        if re.match(r'^\+?\d[\d\s\-().]{6,}$', text_lower):
            return False  # ✅ keep phone numbers
        if re.match(r'#\w{3,}', text_lower):
            return False

        # Don’t reject short but valid patterns like “No”, “PO”, etc.
        if len(text_lower) < 3 and text_lower not in {"no", "po", "id"} and not re.match(r'^\+?\d+$', text_lower):
            return True

        # Avoid filtering based on leading non-word if it’s part of a phone/email
        if re.match(r'^[^\w\s]+', text_lower) and not re.match(r'^\+?\d', text_lower):
            return True

        return any(re.search(p, text_lower) for p in misc_patterns)


    def _detect_table(self, current_index: int, region_keys: List[str],
                     regions: Dict, processed_regions: set) -> Tuple[bool, List[str], int]:
        """Detect table structure"""
        header_regions = []
        j = current_index

        while j < len(region_keys):
            region = region_keys[j]
            if region in processed_regions:
                j += 1
                continue

            region_text = [item['text'].strip() for item in regions[region] if item['text'].strip()]
            region_analysis = self.analyzer.analyze_region_content(region_text)

            semantic_header_count = len(region_analysis['semantic_headers'])

            if region_analysis['is_orphan_keys'] and 1 <= semantic_header_count <= 2:
                header_regions.append(region)
                j += 1
            else:
                break

        if len(header_regions) < self.config.table_min_headers:
            return False, [], current_index

        # Validate data regions exist
        data_start_idx = j
        consecutive_value_regions = 0
        expected_columns = len(header_regions)

        k = data_start_idx
        while k < len(region_keys) and consecutive_value_regions < expected_columns:
            region = region_keys[k]
            if region in processed_regions:
                k += 1
                continue

            region_text = [item['text'].strip() for item in regions[region] if item['text'].strip()]
            region_analysis = self.analyzer.analyze_region_content(region_text)

            if region_analysis['is_orphan_values'] and region_analysis['num_values'] > 0:
                consecutive_value_regions += 1
                k += 1
            else:
                break

        is_table = consecutive_value_regions >= expected_columns
        return is_table, header_regions, data_start_idx

    def _process_table(self, table_name: str, header_regions: List[str],
                      data_start_idx: int, region_keys: List[str], regions: Dict,
                      processed_regions: set, used_values: set, result_groups: Dict) -> int:
        """Process table structure with proper matrix formation - ONE REGION = ONE VALUE"""

        # Extract unique headers
        unique_headers = []
        seen_headers = set()

        for header_region in header_regions:
            region_texts = [item['text'].strip() for item in regions[header_region]
                          if item['text'].strip()]
            region_analysis = self.analyzer.analyze_region_content(region_texts)

            for header in region_analysis['semantic_headers']:
                if header not in seen_headers:
                    unique_headers.append(header)
                    seen_headers.add(header)

        # Find data regions
        data_regions = []
        j = data_start_idx

        while j < len(region_keys):
            data_region = region_keys[j]
            if data_region in processed_regions:
                j += 1
                continue

            region_text = [item['text'].strip() for item in regions[data_region]
                         if item['text'].strip()]
            data_analysis = self.analyzer.analyze_region_content(region_text)

            if data_analysis['is_orphan_values']:
                data_regions.append(data_region)
                j += 1
            else:
                break

        # Populate table with proper matrix formation
       
        table_rows = []
        current_row = {}
        header_index = 0
        num_columns = len(unique_headers)

        for data_region in data_regions:
            region_texts = [item['text'].strip() for item in regions[data_region]
                          if item['text'].strip()]

            # Collect all non-key texts in this region
            region_values = []
            for text in region_texts:
                is_key, _ = self.key_map.is_potential_key(text)
                if not is_key:
                    region_values.append(text.strip())

            if not region_values:
                continue

            # **CRITICAL FIX**: Combine ALL values in region into ONE value
            combined_value = ' '.join(region_values)

            # Assign this combined value to the current header
            if header_index < num_columns:
                current_header = unique_headers[header_index]
                current_row[current_header] = combined_value

                # Mark all individual texts as used
                for val in region_values:
                    used_values.add(val)

                header_index += 1

                # If row is complete, save it and start new row
                if header_index >= num_columns:
                    table_rows.append(current_row.copy())
                    current_row = {}
                    header_index = 0

        # Handle incomplete last row - fill with empty strings
        if current_row:
            for i in range(header_index, num_columns):
                current_row[unique_headers[i]] = ""
            table_rows.append(current_row)

        # Ensure all rows have all columns (matrix validation)
        validated_rows = []
        for row in table_rows:
            validated_row = {}
            for header in unique_headers:
                validated_row[header] = row.get(header, "")
            validated_rows.append(validated_row)

        result_groups['table_data'][f'table_{table_name}'] = {
            'headers': unique_headers,
            'rows': validated_rows,
            'num_columns': len(unique_headers),
            'num_rows': len(validated_rows)
        }

        # Mark regions as processed
        processed_regions.update(header_regions)
        processed_regions.update(data_regions)

        return j - data_start_idx + len(header_regions)


class EnhancedInvoiceAnalyzer:


    def __init__(self, model_type='easyocr', config: Optional[InvoiceConfig] = None):
        self.model_type = model_type
        self.config = config or InvoiceConfig()

        # Initialize components
        self.pattern_mgr = PatternManager()
        self.key_map = KeyMemoryMap()
        self.region_grouper = RegionGrouper(self.config)
        self.region_analyzer = RegionAnalyzer(self.key_map, self.pattern_mgr, self.config)
        self.kv_extractor = KeyValueExtractor(self.key_map, self.pattern_mgr,
                                              self.region_analyzer, self.config)

        self.setup_model()

    def setup_model(self):
        """Setup OCR model"""
        if self.model_type == 'easyocr':
            self.reader = easyocr.Reader(['en'])

    def extract_text_with_ocr(self, image_path: str) -> List[Dict]:
        """Extract text with bounding boxes using OCR"""
        image = cv2.imread(image_path)

        if self.model_type == 'easyocr':
            results = self.reader.readtext(
                image_path,
                min_size=1,
                text_threshold=0.5,
                low_text=0.35,
                link_threshold=0.01,
                canvas_size=2560,
                mag_ratio=1.8,
                detail=1,
                paragraph=False
            )

            extracted_data = []
            for (bbox, text, confidence) in results:
                x_coords = [point[0] for point in bbox]
                y_coords = [point[1] for point in bbox]

                x_min, x_max = min(x_coords), max(x_coords)
                y_min, y_max = min(y_coords), max(y_coords)

                extracted_data.append({
                    'text': text,
                    'confidence': confidence,
                    'bbox': [x_min, y_min, x_max, y_max],
                    'center': [(x_min + x_max) / 2, (y_min + y_max) / 2]
                })

            return extracted_data

        return []

    def group_text_by_regions(self, extracted_data: List[Dict]) -> Dict[str, List[Dict]]:
        """Group text by spatial regions - O(n log n) optimized"""
        return self.region_grouper.group_text_by_regions(extracted_data)

    def extract_key_value_pairs_from_regions(self, regions: Dict[str, List[Dict]]) -> Dict:
        """Extract key-value pairs with optimized processing"""
        return self.kv_extractor.extract_key_value_pairs_from_regions(regions)

import cv2
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from typing import Dict, List, Optional
import os


class RegionVisualizer:
    """Visualizes regions detected by EnhancedInvoiceAnalyzer"""
    
    def __init__(self, output_dir: str = "./visualizations"):
        """
        Initialize RegionVisualizer
        
        Args:
            output_dir: Directory to save visualization images
        """
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
    
    def _generate_distinct_colors(self, n: int) -> List[tuple]:
        """Generate n visually distinct colors"""
        colors = []
        for i in range(n):
            hue = i / n
            c = plt.cm.hsv(hue)
            colors.append(c[:3])
        return colors
    
    def visualize_simple(self, image_path: str, regions: Dict[str, List[Dict]], 
                        filename: str = "regions_simple.png",
                        figsize: tuple = (20, 14)) -> str:
        """
        Create simple visualization with bounding boxes
        
        Args:
            image_path: Path to invoice image
            regions: Regions dictionary from group_text_by_regions()
            filename: Output filename
            figsize: Figure size (width, height)
            
        Returns:
            Path to saved image
        """
        # Read image
        image = cv2.imread(image_path)
        image_rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        
        # Create figure
        fig, ax = plt.subplots(1, 1, figsize=figsize)
        ax.imshow(image_rgb)
        
        # Generate colors
        num_regions = len(regions)
        colors = self._generate_distinct_colors(num_regions)
        
        # Draw each region
        for idx, (region_name, items) in enumerate(sorted(regions.items(), 
                                                           key=lambda x: int(x[0].split('_')[1]))):
            color = colors[idx]
            region_num = region_name.split('_')[1]
            
            # Draw all bboxes in this region
            for item in items:
                bbox = item['bbox']
                x_min, y_min, x_max, y_max = bbox
                
                rect = Rectangle((x_min, y_min), 
                               x_max - x_min, 
                               y_max - y_min,
                               linewidth=2,
                               edgecolor=color,
                               facecolor='none',
                               alpha=0.8)
                ax.add_patch(rect)
            
            # Add region label at first item
            first_bbox = items[0]['bbox']
            ax.text(first_bbox[0], first_bbox[1] - 5, 
                   f"R{region_num}",
                   color=color,
                   fontsize=10,
                   fontweight='bold',
                   bbox=dict(boxstyle='round,pad=0.3', 
                           facecolor='white', 
                           edgecolor=color,
                           alpha=0.8))
        
        ax.axis('off')
        ax.set_title('Region Visualization (Simple)', fontsize=16, fontweight='bold', pad=20)
        
        # Save
        output_path = os.path.join(self.output_dir, filename)
        plt.tight_layout()
        plt.savefig(output_path, dpi=150, bbox_inches='tight')
        plt.close()
        
        return output_path
    
    def visualize_detailed(self, image_path: str, regions: Dict[str, List[Dict]], 
                          filename: str = "regions_detailed.png",
                          figsize: tuple = (24, 16)) -> str:
        """
        Create detailed visualization with text content
        
        Args:
            image_path: Path to invoice image
            regions: Regions dictionary from group_text_by_regions()
            filename: Output filename
            figsize: Figure size (width, height)
            
        Returns:
            Path to saved image
        """
        # Read image
        image = cv2.imread(image_path)
        image_rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        
        # Create figure with two subplots
        fig = plt.figure(figsize=figsize)
        
        # Left subplot: Image with regions
        ax1 = plt.subplot(1, 2, 1)
        ax1.imshow(image_rgb)
        
        # Generate colors
        num_regions = len(regions)
        colors = self._generate_distinct_colors(num_regions)
        
        # Right subplot: Text content
        ax2 = plt.subplot(1, 2, 2)
        ax2.axis('off')
        
        text_content = []
        
        # Draw each region
        for idx, (region_name, items) in enumerate(sorted(regions.items(), 
                                                           key=lambda x: int(x[0].split('_')[1]))):
            color = colors[idx]
            region_num = region_name.split('_')[1]
            
            # Collect text for this region
            region_texts = [item['text'] for item in items]
            text_content.append(f"Region {region_num}: {' | '.join(region_texts)}")
            
            # Draw all bboxes in this region
            for item in items:
                bbox = item['bbox']
                x_min, y_min, x_max, y_max = bbox
                
                rect = Rectangle((x_min, y_min), 
                               x_max - x_min, 
                               y_max - y_min,
                               linewidth=2,
                               edgecolor=color,
                               facecolor=color,
                               alpha=0.2)
                ax1.add_patch(rect)
            
            # Calculate region centroid for label
            centroids_x = [item['center'][0] for item in items]
            centroids_y = [item['center'][1] for item in items]
            centroid_x = sum(centroids_x) / len(centroids_x)
            centroid_y = sum(centroids_y) / len(centroids_y)
            
            # Add region number at centroid
            ax1.text(centroid_x, centroid_y, 
                    f"R{region_num}",
                    color='white',
                    fontsize=12,
                    fontweight='bold',
                    ha='center',
                    va='center',
                    bbox=dict(boxstyle='round,pad=0.5', 
                            facecolor=color,
                            edgecolor='white',
                            linewidth=2,
                            alpha=0.9))
        
        ax1.axis('off')
        ax1.set_title('Regions on Image', fontsize=14, fontweight='bold')
        
        # Display text content
        text_str = '\n\n'.join(text_content)
        ax2.text(0.05, 0.95, text_str, 
                transform=ax2.transAxes,
                fontsize=9,
                verticalalignment='top',
                fontfamily='monospace',
                wrap=True)
        ax2.set_title('Region Text Content', fontsize=14, fontweight='bold')
        
        # Save
        output_path = os.path.join(self.output_dir, filename)
        plt.tight_layout()
        plt.savefig(output_path, dpi=150, bbox_inches='tight')
        plt.close()
        
        return output_path
    
    def visualize_centers(self, image_path: str, regions: Dict[str, List[Dict]], 
                         filename: str = "regions_centers.png",
                         figsize: tuple = (20, 14)) -> str:
        """
        Visualize region centers and reading order
        
        Args:
            image_path: Path to invoice image
            regions: Regions dictionary from group_text_by_regions()
            filename: Output filename
            figsize: Figure size (width, height)
            
        Returns:
            Path to saved image
        """
        # Read image
        image = cv2.imread(image_path)
        image_rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        
        fig, ax = plt.subplots(1, 1, figsize=figsize)
        ax.imshow(image_rgb, alpha=0.5)
        
        # Generate colors
        num_regions = len(regions)
        colors = self._generate_distinct_colors(num_regions)
        
        # Plot each region's items and their centers
        for idx, (region_name, items) in enumerate(sorted(regions.items(), 
                                                           key=lambda x: int(x[0].split('_')[1]))):
            color = colors[idx]
            region_num = region_name.split('_')[1]
            
            # Plot all centers in this region
            centers = [item['center'] for item in items]
            centers_x = [c[0] for c in centers]
            centers_y = [c[1] for c in centers]
            
            # Plot centers
            ax.scatter(centers_x, centers_y, c=[color], s=100, 
                      alpha=0.7, edgecolors='white', linewidths=2,
                      label=f'Region {region_num}')
            
            # Connect centers in reading order
            if len(centers) > 1:
                for i in range(len(centers) - 1):
                    ax.plot([centers_x[i], centers_x[i+1]], 
                           [centers_y[i], centers_y[i+1]], 
                           color=color, linewidth=1.5, alpha=0.5)
            
            # Add region label at first center
            ax.text(centers_x[0], centers_y[0] - 20, 
                   f"R{region_num}",
                   color='white',
                   fontsize=10,
                   fontweight='bold',
                   ha='center',
                   bbox=dict(boxstyle='round,pad=0.3', 
                           facecolor=color,
                           edgecolor='white',
                           linewidth=2,
                           alpha=0.9))
        
        ax.axis('off')
        ax.set_title('Region Centers and Reading Order', fontsize=16, fontweight='bold', pad=20)
        
        # Add legend (showing only first 10 regions to avoid clutter)
        handles, labels = ax.get_legend_handles_labels()
        if len(handles) > 10:
            ax.legend(handles[:10], labels[:10], loc='upper right', fontsize=8)
        else:
            ax.legend(loc='upper right', fontsize=8)
        
        # Save
        output_path = os.path.join(self.output_dir, filename)
        plt.tight_layout()
        plt.savefig(output_path, dpi=150, bbox_inches='tight')
        plt.close()
        
        return output_path
    
    def visualize_all(self, image_path: str, regions: Dict[str, List[Dict]], 
                     prefix: str = "") -> Dict[str, str]:
        """
        Generate all visualization types at once
        
        Args:
            image_path: Path to invoice image
            regions: Regions dictionary from group_text_by_regions()
            prefix: Optional prefix for filenames
            
        Returns:
            Dictionary with paths to all saved images
        """
        paths = {}
        
        # Generate all three visualizations
        paths['simple'] = self.visualize_simple(
            image_path, regions, 
            f"{prefix}regions_simple.png" if prefix else "regions_simple.png"
        )
        
        paths['detailed'] = self.visualize_detailed(
            image_path, regions, 
            f"{prefix}regions_detailed.png" if prefix else "regions_detailed.png"
        )
        
        paths['centers'] = self.visualize_centers(
            image_path, regions, 
            f"{prefix}regions_centers.png" if prefix else "regions_centers.png"
        )
    
        return paths
    
    def print_region_summary(self, regions: Dict[str, List[Dict]]):

        for region_name, items in sorted(regions.items(), 
                                         key=lambda x: int(x[0].split('_')[1])):
            region_num = region_name.split('_')[1]
         
            for i, item in enumerate(items, 1):
                center = item['center']
                confidence = item.get('confidence', 0)


def extract_invoice_key_values(image_path: str,
                               model_type: str = 'easyocr',
                               horizontal_threshold: int = 40,
                               vertical_threshold: int = 95,
                               confidence_threshold: float = 0.3,
                               visualize: bool = True,
                               output_dir: str = "./visualizations") -> Tuple[Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, Dict, List, List]:
    
    # Create configuration
    config = InvoiceConfig(
        horizontal_threshold=horizontal_threshold,
        vertical_threshold=vertical_threshold,
        confidence_threshold=confidence_threshold
    )

    # Initialize optimized analyzer
    analyzer = EnhancedInvoiceAnalyzer(model_type=model_type, config=config)

    # Step 1: Extract text with OCR
    extracted_data = analyzer.extract_text_with_ocr(image_path)

    # Step 2: Group text by regions (O(n log n))
    regions = analyzer.group_text_by_regions(extracted_data)

    # # Step 2.5: Visualize regions (optional)
    # if visualize and regions:
    #     visualizer = RegionVisualizer(output_dir=output_dir)
        
    #     # Generate all visualizations
    #     viz_paths = visualizer.visualize_all(image_path, regions)
        
    #     visualizer.print_region_summary(regions)
        
    #     for viz_type, path in viz_paths.items():
    #         pass

    # # Step 3: Extract key-value pairs (optimized single-pass)
    results = analyzer.extract_key_value_pairs_from_regions(regions)

    # Unpack the tuple
    (invoice_info, company_info, contact_info, financial_info, item_info,
     shipping_info, payment_info, signature_info, table_data, 
     other_extracted_data, unpaired_keys, unpaired_values) = results

    return results
