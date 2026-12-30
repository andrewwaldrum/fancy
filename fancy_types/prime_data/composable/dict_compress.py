from collections import Counter
import re
import json

class MiniDictionaryCompressorV3:
    def __init__(self, max_dict_size=256):
        self.max_dict_size = max_dict_size
        self.word_to_code = {}
        self.code_to_word = {}

    def build_dictionary(self, texts):
        """Builds dictionary from a list of texts."""
        words = []
        for text in texts:
            words.extend(re.findall(r'\w+', text.lower()))
        common_words = [w for w, _ in Counter(words).most_common(self.max_dict_size)]
        self.word_to_code = {word: idx for idx, word in enumerate(common_words)}
        self.code_to_word = {idx: word for word, idx in self.word_to_code.items()}

    def compress(self, text):
        """Compress text into a binary format using dictionary codes."""
        tokens = re.findall(r'\w+|\W+', text)
        compressed_bytes = bytearray()
        for token in tokens:
            lower_token = token.lower()
            if lower_token.strip() and lower_token in self.word_to_code:
                compressed_bytes.append(self.word_to_code[lower_token])  # single byte code
            else:
                compressed_bytes.append(255)  # 255 as escape code for raw data
                raw_bytes = token.encode('utf-8')
                compressed_bytes.append(len(raw_bytes))
                compressed_bytes.extend(raw_bytes)
        return bytes(compressed_bytes)

    def decompress(self, compressed_data):
        """Decompress binary data back into text."""
        idx = 0
        output_tokens = []
        while idx < len(compressed_data):
            code = compressed_data[idx]
            idx += 1
            if code == 255:  # raw data
                length = compressed_data[idx]
                idx += 1
                raw_token = compressed_data[idx:idx+length].decode('utf-8')
                idx += length
                output_tokens.append(raw_token)
            else:
                output_tokens.append(self.code_to_word.get(code, f"<UNK:{code}>"))
        return ''.join(output_tokens)

    def save_dictionary(self, file_path):
        """Save dictionary to a JSON file."""
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(self.word_to_code, f)

    def load_dictionary(self, file_path):
        """Load dictionary from a JSON file."""
        with open(file_path, 'r', encoding='utf-8') as f:
            self.word_to_code = json.load(f)
            self.code_to_word = {v: k for k, v in self.word_to_code.items()}


# --- Example usage ---
texts = [
    "The cat is on the mat",
    "The dog is on the mat",
    "The cat chased the dog",
    "A dog is on the rug"
]

compressor = MiniDictionaryCompressorV3(max_dict_size=10)
compressor.build_dictionary(texts)

example_text = "The cat is on the mat!"
compressed = compressor.compress(example_text)
decompressed = compressor.decompress(compressed)

# Save dictionary
compressor.save_dictionary("compression_dict_v3.json")

print("Dictionary:", compressor.word_to_code)
print("Compressed (raw bytes):", compressed)
print("Decompressed:", decompressed)