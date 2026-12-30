import math
import random

# --- RSA Accumulator Example ---

# 1. Generate a (small) RSA modulus for demonstration (In real use, p and q must be large primes)
def generate_rsa_modulus(bits=512):
    # Use small primes here just for demo (DO NOT USE IN PRODUCTION)
    def get_prime(bits):
        while True:
            n = random.getrandbits(bits)
            if n % 2 == 0:
                continue
            # primality test
            if all(n % i != 0 for i in range(3, int(math.sqrt(n)) + 1, 2)):
                return n
    p = get_prime(bits // 2)
    q = get_prime(bits // 2)
    return p * q

# 2. Basic RSA Accumulator class
class RSAAccumulator:
    def __init__(self, N, g=2):
        self.N = N
        self.g = g
        self.value = g  # start with generator
        self.elements = []  # track elements for witness generation
    
    def add(self, x):
        # Add a new element x to the accumulator
        self.value = pow(self.value, x, self.N)
        self.elements.append(x)
    
    def get_witness(self, x):
        # Witness is g^(product of all elements except x)
        if x not in self.elements:
            raise ValueError(f"Element {x} not in accumulator.")
        exponent = 1
        for e in self.elements:
            if e != x:
                exponent *= e
        return pow(self.g, exponent, self.N)
    
    def verify(self, x, witness):
        # Verify that x is in the accumulator: witness^x mod N == accumulator value
        return pow(witness, x, self.N) == self.value

# --- Demo ---
N = generate_rsa_modulus(bits=64)  # small modulus for demo
acc = RSAAccumulator(N)

# Add elements (should be primes in a real accumulator)
elements = [3, 5, 7]
for e in elements:
    acc.add(e)

# Generate a witness for 5
witness_for_5 = acc.get_witness(5)
verification = acc.verify(5, witness_for_5)

print(f"RSA Modulus N: {N}")
print(f"Accumulator Value: {acc.value}")
print(f"Witness for 5: {witness_for_5}")
print(f"Verification of 5: {verification}")