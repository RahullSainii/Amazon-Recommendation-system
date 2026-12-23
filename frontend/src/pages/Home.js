import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { Link, useNavigate, useParams, Navigate } from 'react-router-dom';
import { Heart, Star, ShoppingCart, Sparkles, Headphones, Laptop, Smartphone } from 'lucide-react';
import Sections, { departments } from '../components/Sections';
import SearchBar from '../components/SearchBar';
import { useAuth } from '../context/AuthContext';
import { useShop } from '../context/ShopContext';
import API_URL from '../lib/apiBase';
import { Compare, Discovery } from '../components/Discovery';
import ProductImage from '../components/ProductImage';

const PAGE_SIZE = 40;

const Home = () => {
    const { section } = useParams();
    const department = departments.find(d => d.key === section);
    if (section && !department) return <Navigate replace to="/" />;
    return <Catalog key={section || 'all'} department={department} />;
};

const Catalog = ({ department }) => {
    const section = department?.key;
    const navigate = useNavigate();
    const { user } = useAuth();
    const { addToCart, toggleWishlist } = useShop();
    const [products, setProducts] = useState([]);
    const [price, setPrice] = useState('');
    const [rating, setRating] = useState('');
    const [compare, setCompare] = useState([]);
    const [revision, refresh] = useState(0);
    const [total, setTotal] = useState(0);
    const [catalogSize, setCatalogSize] = useState(null);

    const [loading, setLoading] = useState(true);
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const [page, setPage] = useState(0);
    const [query, setQuery] = useState('');
    const [message, setMessage] = useState('');
    useEffect(() => { if (section) window.scrollTo(0, 0); }, [section]);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setFailed(false);
        const timer = setTimeout(async () => {
            try {
                const { data } = await axios.get(`${API_URL}/api/products`, {
                    params: {
                        limit: PAGE_SIZE, price, rating, offset: page * PAGE_SIZE, paginate: 1,
                        q: query.trim(), section,
                    },
                    signal: controller.signal,
                    timeout: 60000,
                });
                if (controller.signal.aborted) return;
                // Support the previous array response during rolling deployments.
                const items = Array.isArray(data) ? data : data.items;
                const count = Array.isArray(data) ? items.length : data.total;
                if (!Array.isArray(items) || !Number.isInteger(count) ||
                    (!items.length && !query.trim() && !price && !rating)) {
                    throw new Error('Catalog unavailable');
                }
                setProducts(items);
                setTotal(count);
                if (!query.trim() && !price && !rating && page === 0) {
                    setCatalogSize(count);
                }
            } catch {
                if (!controller.signal.aborted) setFailed(true);
            } finally {
                if (!controller.signal.aborted) setLoading(false);
            }
        }, query ? 300 : 0);
        return () => {
            clearTimeout(timer);
            controller.abort();
        };
    }, [page, query, section, attempt, price, rating]);

    const handleSearch = (value) => {
        setQuery(value);
        setPage(0);
    };

    const showToast = (msg) => {
        setMessage(msg);
        setTimeout(() => setMessage(''), 2000);
    };

    const handleAddToCart = async (productId) => {
        if (!user) return navigate('/login');
        try {
            await addToCart(productId, 1);
            showToast('Added to cart');
            refresh(n => n + 1);
        } catch {
            showToast('Could not add to cart');
        }
    };

    const handleWishlist = async (productId) => {
        if (!user) return navigate('/login');
        try {
            const result = await toggleWishlist(productId);
            showToast(result.in_wishlist ? 'Added to wishlist' : 'Removed from wishlist');
        } catch {
            showToast('Could not update wishlist');
        }
    };

    return (
        <div className="container" style={{ paddingTop: '32px', paddingBottom: '48px' }}>
            {department ? (
                <header className="section-title">
                    <Link to={user ? '/dashboard' : '/'}>{user ? 'My dashboard' : 'Home'}</Link>
                    <h1>{department.label}</h1>
                </header>
            ) : (
                <section className="store-hero">
                    <div>
                        <small>AMAZONRECS   /   {catalogSize?.toLocaleString() ?? '…'} PRODUCTS</small>
                        <h1>Discover products<br />you’ll love.</h1>
                        <p>Shop by section or explore picks based on your activity.</p>
                        <Link to={user ? '/dashboard' : '/signup'} className="btn btn-primary">
                            <Sparkles size={16} /> {user ? 'See my dashboard' : 'Get personalized picks'}
                        </Link>
                    </div>
                    <div className="collection-art" aria-hidden="true">
                        <Laptop /><Headphones /><Smartphone />
                    </div>
                </section>
            )}
            <Sections active={section || ''} />
            {user && !query && !price && !rating && page === 0 && <Discovery key={revision} section={section} />}
            <Compare items={compare} clear={() => setCompare([])} />

            {/* Search & Filters */}
            <div style={styles.searchRow} className="animate-fade-in-up">
                <SearchBar onSearch={handleSearch} />
                <div className="filters">
                    <select aria-label="Maximum price" value={price} onChange={e => { setPrice(e.target.value); setPage(0); }}>
                        <option value="">All prices</option>
                        {[10, 25, 50, 100, 250].map(v => <option key={v} value={v}>Up to ${v}</option>)}
                    </select>
                    <select aria-label="Minimum rating" value={rating} onChange={e => { setRating(e.target.value); setPage(0); }}>
                        <option value="">All ratings</option>
                        {[4, 3, 2].map(v => <option key={v} value={v}>{v} stars &amp; up</option>)}
                    </select>
                </div>
            </div>

            {/* Results Count */}
            <div style={styles.resultsBar}>
                <h2 style={{ fontSize: '1.2rem', fontWeight: 700 }}>
                    {department ? 'Browse ' + department.label : 'All Products'}
                </h2>
                <span style={{ color: 'var(--clr-text-muted)', fontSize: '0.88rem' }}>
                    {!failed && !loading && `${total.toLocaleString()} results`}
                </span>
            </div>

            {loading ? (
                <div role="status">Loading products...
                    <div className="product-grid">{Array.from({ length: 4 }, (_, i) =>
                        <div className="skeleton" key={i} style={{ height: 280, borderRadius: 18 }} />)}</div>
                </div>
            ) : failed ? (
                <div style={styles.emptyState} role="alert">
                    <p>We couldn’t load the catalog. Please try again.</p>
                    <button className="btn btn-primary" onClick={() => setAttempt(n => n + 1)}>Retry</button>
                </div>
            ) : (
                <>
                    <div className="product-grid">
                        {products.map((product, i) => (
                            <ProductCard
                                key={product.product_id}
                                product={product}
                                index={i}
                                onAddToCart={handleAddToCart}
                                selected={compare.some(p => p.product_id === product.product_id)}
                                onCompare={checked => {
                                    if (checked && compare.length >= 3) return showToast('Choose up to three products');
                                    setCompare(checked ? [...compare, product] : compare.filter(p => p.product_id !== product.product_id));
                                }}
                                onWishlist={handleWishlist}
                            />
                        ))}
                    </div>

                    {products.length === 0 && (
                        <div style={styles.emptyState}>
                            <p>No products found. Try a different search or category.</p>
                        </div>
                    )}

                    {total > PAGE_SIZE && (
                        <nav aria-label="Product pages" style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 16, marginTop: 24 }}>
                            <button className="btn btn-primary" disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
                            <span>Page {page + 1} of {Math.ceil(total / PAGE_SIZE)}</span>
                            <button className="btn btn-primary" disabled={(page + 1) * PAGE_SIZE >= total} onClick={() => setPage(page + 1)}>Next</button>
                        </nav>
                    )}
                </>
            )}

            {/* Toast */}
            {message && <div className="toast">{message}</div>}
        </div>
    );
};

const ProductCard = ({ product, index, onAddToCart, onWishlist, selected, onCompare }) => {
    return (
        <div className={`card animate-fade-in-up stagger-${(index % 8) + 1}`} style={styles.productCard}>
            <Link to={`/product/${product.product_id}`} style={{ textDecoration: 'none', color: 'inherit' }}>
                <div style={styles.imageSpacing}>
                    <ProductImage src={product.img_link} alt={product.product_name} height={200} />
                </div>
                <h3 style={styles.productName}>{product.product_name}</h3>
            </Link>

            <div style={styles.ratingRow}>
                <Star size={14} fill="#f08804" color="#f08804" />
                <span style={styles.ratingText}>{product.rating}</span>
                <span style={styles.ratingCount}>({product.rating_count})</span>
            </div>

            <div style={styles.priceRow}>
                <span style={styles.price}>{product.discounted_price}</span>
                {product.actual_price && product.actual_price !== product.discounted_price && (
                    <span style={styles.originalPrice}>{product.actual_price}</span>
                )}
                {product.discount_percentage && (
                    <span className="badge badge-success" style={{ fontSize: '0.65rem' }}>
                        {product.discount_percentage} OFF
                    </span>
                )}
            </div>

            <label className="compare-check"><input type="checkbox" checked={selected}
                onChange={e => onCompare(e.target.checked)} />Compare</label>
            <div style={styles.actionRow}>
                <button
                    onClick={(e) => { e.preventDefault(); onAddToCart(product.product_id); }}
                    className="btn btn-primary"
                    style={{ flex: 1, fontSize: '0.82rem', padding: '8px 12px' }}
                >
                    <ShoppingCart size={14} />
                    Add to Cart
                </button>
                <button
                    onClick={(e) => { e.preventDefault(); onWishlist(product.product_id); }}
                    className="btn-icon"
                    title="Add to wishlist"
                >
                    <Heart size={16} />
                </button>
            </div>
        </div>
    );
};

const styles = {
    searchRow: {
        marginBottom: '28px',
    },
    resultsBar: {
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        marginBottom: '20px',
    },
    productCard: {
        padding: '16px',
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
    },
    imageSpacing: {
        marginBottom: '4px',
    },
    productName: {
        fontSize: '0.92rem',
        fontWeight: 600,
        lineHeight: 1.35,
        display: '-webkit-box',
        WebkitLineClamp: 2,
        WebkitBoxOrient: 'vertical',
        overflow: 'hidden',
        color: 'var(--clr-text)',
    },
    ratingRow: {
        display: 'flex',
        alignItems: 'center',
        gap: '4px',
    },
    ratingText: {
        fontSize: '0.85rem',
        fontWeight: 700,
        color: 'var(--clr-star)',
    },
    ratingCount: {
        fontSize: '0.78rem',
        color: 'var(--clr-text-muted)',
    },
    priceRow: {
        display: 'flex',
        alignItems: 'center',
        gap: '8px',
        flexWrap: 'wrap',
    },
    price: {
        fontSize: '1.15rem',
        fontWeight: 800,
        color: 'var(--clr-text)',
    },
    originalPrice: {
        fontSize: '0.82rem',
        color: 'var(--clr-text-muted)',
        textDecoration: 'line-through',
    },
    actionRow: {
        display: 'flex',
        gap: '8px',
        marginTop: 'auto',
        paddingTop: '4px',
    },
    emptyState: {
        textAlign: 'center',
        padding: '48px',
        color: 'var(--clr-text-muted)',
    },
};

export default Home;
